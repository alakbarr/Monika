"""Wave 1 tests: cold-start safety, guardian, preflight/recovery, deal UTC, partial TP1, margin spin-loop."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.agent.monitors import margin_monitor, process_guardian, startup_watchdog
from monika.application.scheduler import _order_reconciler_helpers as orh
from monika.application.scheduler import _trailing_stop_helpers as tsh
from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
from monika.core.primitives.event_bus import TickPriceEvent
from monika.domain.execution.order_emulator import ClientOrderEmulator
from monika.domain.risk.position_math import extract_mt5_close_deal_utc
from monika.infrastructure.brokers.mt5.client import MT5Client
from monika.infrastructure.database.models import Position, TradeOutcome
from monika.infrastructure.database.repositories.scheduler_trade_repository import SqlAlchemySchedulerTradeRepository


def test_extract_mt5_close_deal_utc_all_branches() -> None:
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    four_d_ago = now - timedelta(days=4)
    naive_now = datetime(2026, 12, 18, 12, 0)
    plus7_now = datetime(2026, 12, 18, 19, 0, tzinfo=timezone(timedelta(hours=7)))

    assert extract_mt5_close_deal_utc(None) is None
    assert extract_mt5_close_deal_utc([]) is None
    assert (
        extract_mt5_close_deal_utc(
            [{"entry": 1, "time": 0}, {"entry": 1, "time": True}, {"entry": 1, "time": float("nan")}]
        )
        is None
    )

    # Naive now_utc + non-UTC aware now_utc
    d_in = SimpleNamespace(entry=0, time=int((four_d_ago - timedelta(hours=2)).timestamp()) + 7200)
    d_out1 = SimpleNamespace(entry=1, time=int((four_d_ago - timedelta(hours=1)).timestamp()) + 7200)
    d_out2 = {"entry": 3, "time": int(four_d_ago.timestamp()) + 7200}
    assert (
        extract_mt5_close_deal_utc([d_in, d_out1, d_out2], broker_offset_seconds=7200, now_utc=naive_now) == four_d_ago
    )
    assert extract_mt5_close_deal_utc([d_in], broker_offset_seconds=7200, now_utc=plus7_now) == four_d_ago - timedelta(
        hours=2
    )

    # Datetime input (naive + aware) and future skew clamping
    d_naive_dt = {"entry": 1, "time": datetime(2026, 12, 17, 10, 0)}
    d_fut_dt = {"entry": 1, "time": now + timedelta(hours=3)}
    assert extract_mt5_close_deal_utc([d_naive_dt], now_utc=now) == datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
    assert extract_mt5_close_deal_utc([d_fut_dt], now_utc=now) == now


@pytest.mark.asyncio
async def test_guardian_primes_heartbeat_before_spawn_and_binds_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from monika.core import paths as core_paths

    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path)
    hb_file = tmp_path / "monika_main.hb"
    stale_ts = 1000.0
    hb_file.write_text(str(stale_ts), encoding="utf-8")

    observed_hb_at_spawn: list[float] = []

    class _FakeProc:
        def __init__(self, **_kwargs: object) -> None:
            self.pid = 4242

        def start(self) -> None:
            observed_hb_at_spawn.append(float(hb_file.read_text(encoding="utf-8").strip()))

        def is_alive(self) -> bool:
            return False

    monkeypatch.setattr(process_guardian.multiprocessing, "Process", _FakeProc)

    sup = process_guardian.GuardianSupervisor(port=9123)
    # Not running yet -> bind_event_loop is a safe no-op
    sup.bind_event_loop(asyncio.get_running_loop())

    sup.force_spawn_process = True  # type: ignore[attr-defined]
    sup.start()
    try:
        assert len(observed_hb_at_spawn) == 1
        assert observed_hb_at_spawn[0] > stale_ts + 1_000_000
        assert sup._heartbeat_task is not None
        assert sup._lag_watchdog_thread is not None
        # Re-binding while task + thread are already alive keeps them idempotently
        orig_task = sup._heartbeat_task
        sup.bind_event_loop(asyncio.get_running_loop())
        assert sup._heartbeat_task is orig_task
    finally:
        sup.stop()

    # Fallback thread path when started outside running loop (run inside worker thread)
    def _start_sync_no_loop() -> None:
        sup_sync = process_guardian.GuardianSupervisor(port=9124)
        sup_sync.force_spawn_process = True  # type: ignore[attr-defined]
        sup_sync.start()
        assert sup_sync._hb_thread is not None
        sup_sync.stop()

    await asyncio.to_thread(_start_sync_no_loop)


@pytest.mark.asyncio
async def test_lifecycle_and_recovery_turn_journal_and_dedupe(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.agent.harness import turn_journal as tj_mod
    from monika.application.agent.monitors import startup_watchdog as sw_mod
    from monika.application.orchestrator.agent import TradingAgent
    from monika.core.container import ServiceContainer
    from monika.core.primitives import turn_marker as tm_mod
    from monika.application.governance import run_manifest as rm_mod

    # 1. TurnJournal lock arms EffectGate & sends alert (also covers alert failure branch)
    eg = SimpleNamespace(require_reconciliation=MagicMock())
    exec_svc = SimpleNamespace(
        effect_gate=eg,
        sync_positions=AsyncMock(),
        reconcile_inflight_orders=AsyncMock(return_value={"total": 0}),
        broker_adapter=None,
    )
    agent = TradingAgent(
        {"environment": "test", "trading": {"paper_trading": {"enabled": True}}},
        dry_run=False,
        container=ServiceContainer(),
    )
    agent.execution_service = exec_svc
    agent.mt5_client = None
    agent.guardian_supervisor = SimpleNamespace(start=MagicMock(), bind_event_loop=MagicMock(), stop=MagicMock())
    agent._register_signals = lambda: None  # type: ignore[method-assign]
    agent._init_components = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr(
        tj_mod,
        "get_turn_journal",
        lambda: SimpleNamespace(recover_pending_journals=lambda: {"broker_reconciliation_required": True}),
    )
    monkeypatch.setattr(tm_mod, "TurnMarkerManager", lambda: SimpleNamespace(check_interrupted=lambda: None))
    monkeypatch.setattr(rm_mod.RunManifestGenerator, "generate", MagicMock(return_value=None))
    monkeypatch.setattr(
        sw_mod,
        "run_cold_start_preflight",
        AsyncMock(
            return_value={
                "ready": True,
                "broker_ping": True,
                "positions_reconciled": True,
                "degraded_paper_mode": True,
            }
        ),
    )

    async def _noop_recovery() -> None:
        return None

    agent._post_restart_recovery = _noop_recovery  # type: ignore[method-assign]
    agent.shutdown_event.set()
    await agent.start()
    eg.require_reconciliation.assert_called_once()
    assert agent._preflight_reconciled is True
    assert agent._mt5_degraded is True

    # 2. Recovery skips duplicate sync when _preflight_reconciled=True, and arms EffectGate if 3x sync fails
    agent_rec = TradingAgent(
        {"environment": "test", "trading": {"paper_trading": {"enabled": False}}},
        dry_run=False,
        container=ServiceContainer(),
    )
    agent_rec.mt5_client = SimpleNamespace(is_connected=AsyncMock(return_value=True), pending_action_manager=None)
    agent_rec.execution_service = SimpleNamespace(
        sync_positions=AsyncMock(side_effect=RuntimeError("boom")),
        reconcile_inflight_orders=AsyncMock(return_value={"total": 0}),
        effect_gate=SimpleNamespace(require_reconciliation=MagicMock()),
        broker_adapter=None,
    )
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    agent_rec._preflight_reconciled = True
    await agent_rec._post_restart_recovery()
    agent_rec.execution_service.sync_positions.assert_not_awaited()

    agent_rec._preflight_reconciled = False
    await agent_rec._post_restart_recovery()
    assert agent_rec.execution_service.sync_positions.await_count == 3
    agent_rec.execution_service.effect_gate.require_reconciliation.assert_called_once()


@pytest.mark.asyncio
async def test_partial_tp1_success_persists_and_order_emulator_branches() -> None:
    # Read-only / failing setattr branch
    class _Frozen:
        trailing_override_json = None

        def __setattr__(self, _k: str, _v: object) -> None:
            raise OSError("read-only")

    tsh.mark_partial_tp1_persisted(_Frozen())

    # Successful partial TP1 close persists flag & adds ticket to done_tickets
    closed: list[tuple[int, float]] = []

    async def _close(ticket: int, lots: float | None = None, **_kw: object) -> dict[str, object]:
        closed.append((ticket, float(lots or 0.0)))
        return {"success": True}

    exec_svc = MagicMock(close_position_by_ticket=_close)
    settings = {
        "trading": {
            "trailing_stop": {
                "enabled": True,
                "partial_tp_enabled": True,
                "partial_tp1_fraction": 0.60,
                "partial_tp1_atr_multiple": 1.0,
                "partial_tp1_be_buffer_atr": 0.05,
                "runner_tp2_atr_multiple": 2.25,
            }
        }
    }
    import monika.application.scheduler.trailing_stop_manager as tsm_mod

    tsm = TrailingStopManager(settings, execution_service=exec_svc)
    pos = SimpleNamespace(
        id=1,
        mt5_ticket=91000,
        symbol="XAUUSD",
        direction="buy",
        volume=1.0,
        entry_price=2600.0,
        sl=2580.0,
        tp=2660.0,
        is_paper=False,
        trailing_override_json=None,
    )
    await tsh.process_config_partial_tp1(tsm_mod, tsm, pos, 2600.0, 2625.0, 2580.0, None, "", 20.0)
    assert closed == [(91000, 0.6)]
    assert tsh.is_partial_tp1_persisted(pos) is True

    # ClientOrderEmulator ignores override without partial_tp1_executed=True
    emu = ClientOrderEmulator(execution_service=exec_svc, settings=settings)
    tracked = await emu.register_position(
        ticket=91001,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2600.0,
        current_sl=2580.0,
        atr=20.0,
        metadata={"volume": 1.0, "trailing_override_json": json.dumps({"mode": "standard"})},
    )
    assert tracked.partial_tp1_executed is False


@pytest.mark.asyncio
async def test_position_synchronizer_and_reconciler_fallback_branches(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(timezone.utc)
    four_d_ago = now - timedelta(days=4)
    pos = Position(
        mt5_ticket=81303,
        symbol="XAUUSD",
        direction="buy",
        volume=0.1,
        entry_price=2600.0,
        sl=2580.0,
        tp=2650.0,
        opened_at=four_d_ago - timedelta(hours=2),
        status="open",
        is_paper=False,
    )
    db_session.add(pos)
    await db_session.commit()

    deltas: list[float] = []

    class _FakeGate:
        async def update_risk_state(self, _sess: object, pnl_delta: float = 0.0, equity: float | None = None) -> None:
            deltas.append(float(pnl_delta))

    # Wide-window fallback via mt5_client.get_deal_history + error swallow branch
    mt5_obj = SimpleNamespace(
        _broker_utc_offset_seconds=7200,
        get_deal_history=AsyncMock(
            return_value=[
                SimpleNamespace(
                    position_id=81303,
                    order=81303,
                    entry=1,
                    profit=-100.0,
                    price=2590.0,
                    reason=4,
                    time=int(now.timestamp()) + 7200,
                )
            ]
        ),
    )
    reconciler = SimpleNamespace(
        dry_run=False,
        settings={"trading": {"paper_trading": {"enabled": False}}},
        broker_adapter=None,
        mt5_client=mt5_obj,
        execution_service=SimpleNamespace(gate=_FakeGate(), _closing_tickets=set()),
        node_tag="abcd",
        expected_magic=20250101,
    )
    from monika.application.scheduler import order_reconciler as or_mod

    monkeypatch.setattr(or_mod, "_trade_store", lambda: SqlAlchemySchedulerTradeRepository())
    await orh.reconcile_positions(reconciler, db_session, [])
    await db_session.commit()
    assert deltas == [-100.0]  # Same-day close MUST apply to today's daily_pnl!


@pytest.mark.asyncio
async def test_preflight_paper_degraded_vs_live_fail_closed() -> None:
    fake_mt5 = MagicMock()
    fake_mt5.is_connected = AsyncMock(return_value=False)

    paper_agent = SimpleNamespace(
        dry_run=False,
        settings={"trading": {"paper_trading": {"enabled": True}}},
        mt5_client=fake_mt5,
        execution_service=None,
    )
    paper_res = await startup_watchdog.run_cold_start_preflight(paper_agent)
    assert paper_res["ready"] is True
    assert paper_res["degraded_paper_mode"] is True
    assert paper_agent._mt5_degraded is True

    live_agent = SimpleNamespace(
        dry_run=False,
        settings={"trading": {"paper_trading": {"enabled": False}}},
        mt5_client=fake_mt5,
        execution_service=None,
    )
    live_res = await startup_watchdog.run_cold_start_preflight(live_agent)
    assert live_res["ready"] is False
    assert live_res.get("degraded_paper_mode") is None


@pytest.mark.asyncio
async def test_sync_positions_fail_closed_and_offline_deal_timestamp(db_session: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    four_d_ago = now - timedelta(days=4)
    pos = Position(
        mt5_ticket=70101,
        symbol="XAUUSD",
        direction="buy",
        volume=0.1,
        entry_price=2600.0,
        sl=2580.0,
        tp=2650.0,
        opened_at=four_d_ago - timedelta(hours=3),
        status="open",
        is_paper=False,
    )
    db_session.add(pos)
    await db_session.commit()

    client = MT5Client({"trading": {"mt5": {"broker_utc_offset_hours": 2.0}}})
    client._broker_utc_offset_seconds = 7200

    # 1. Disconnected -> fail closed, DB position stays open
    client.ensure_connected = AsyncMock(return_value=False)
    res_disc = await client.sync_positions_from_mt5(db_session)
    assert res_disc["skipped"] is True and res_disc["reason"] == "mt5_disconnected"
    await db_session.refresh(pos)
    assert pos.status == "open"

    # 2. Query returns None -> fail closed, DB position stays open
    client.ensure_connected = AsyncMock(return_value=True)
    client.get_open_positions = AsyncMock(return_value=None)  # type: ignore[assignment]
    client.get_orders = AsyncMock(return_value=[])
    res_none = await client.sync_positions_from_mt5(db_session)
    assert res_none["skipped"] is True and res_none["reason"] == "mt5_query_none"
    await db_session.refresh(pos)
    assert pos.status == "open"

    # 3. Connected and genuinely closed 4d ago -> stamps real deal UTC time, not NOW()
    fake_deal = SimpleNamespace(
        position_id=70101,
        order=70101,
        entry=1,
        profit=-200.0,
        price=2580.0,
        reason=4,
        time=int(four_d_ago.timestamp()) + 7200,
    )
    client.get_open_positions = AsyncMock(return_value=[])
    client._run = AsyncMock(return_value=[fake_deal])
    res_ok = await client.sync_positions_from_mt5(db_session)
    assert res_ok["closed_in_db"] == 1
    await db_session.refresh(pos)
    assert pos.status == "closed"
    closed_utc = pos.closed_at if pos.closed_at.tzinfo is not None else pos.closed_at.replace(tzinfo=timezone.utc)
    assert abs((closed_utc - four_d_ago).total_seconds()) < 2.0


@pytest.mark.asyncio
async def test_order_reconciler_offline_pnl_routing_and_sl_reason(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(timezone.utc)
    four_d_ago = now - timedelta(days=4)
    pos = Position(
        mt5_ticket=80202,
        symbol="XAUUSD",
        direction="buy",
        volume=0.1,
        entry_price=2600.0,
        sl=2580.0,
        tp=2650.0,
        opened_at=four_d_ago - timedelta(hours=3),
        status="open",
        is_paper=False,
    )
    db_session.add(pos)
    await db_session.commit()

    fake_deal = {
        "position_id": 80202,
        "order": 80202,
        "entry": 1,
        "profit": -500.0,
        "price": 2580.0,
        "reason": 4,  # DEAL_REASON_SL
        "time": int(four_d_ago.timestamp()) + 7200,
    }
    deltas: list[float] = []

    class _FakeGate:
        async def update_risk_state(self, _sess: object, pnl_delta: float = 0.0, equity: float | None = None) -> None:
            deltas.append(float(pnl_delta))

    async def _fake_deal_hist(ticket: int | None = None, **_kw: object) -> list[dict[str, object]]:
        return [] if ticket is not None else [fake_deal]

    reconciler = SimpleNamespace(
        dry_run=False,
        settings={"trading": {"paper_trading": {"enabled": False}}},
        broker_adapter=SimpleNamespace(
            get_deal_history=_fake_deal_hist,
            get_account_info=AsyncMock(return_value={"equity": 9500.0}),
        ),
        mt5_client=SimpleNamespace(_broker_utc_offset_seconds=7200),
        execution_service=SimpleNamespace(gate=_FakeGate(), _closing_tickets=set()),
        node_tag="abcd",
        expected_magic=20250101,
    )

    from monika.application.scheduler import order_reconciler as or_mod

    monkeypatch.setattr(or_mod, "_trade_store", lambda: SqlAlchemySchedulerTradeRepository())
    await orh.reconcile_positions(reconciler, db_session, [])
    await db_session.commit()

    assert deltas == [0.0]  # 4d-old close MUST NOT poison today's daily_pnl!
    outcome = (await db_session.execute(select(TradeOutcome).where(TradeOutcome.position_id == pos.id))).scalar_one()
    assert outcome.exit_reason == "sl_hit"
    assert outcome.holding_hours is not None and abs(outcome.holding_hours - 3.0) < 0.05


@pytest.mark.asyncio
async def test_partial_tp1_persisted_across_restart() -> None:
    assert tsh.is_partial_tp1_persisted(SimpleNamespace(trailing_override_json=None)) is False
    assert tsh.is_partial_tp1_persisted(SimpleNamespace(trailing_override_json="{bad")) is False

    pos = SimpleNamespace(
        id=1,
        mt5_ticket=90099,
        symbol="XAUUSD",
        direction="buy",
        volume=1.0,
        entry_price=2600.0,
        sl=2580.0,
        tp=2660.0,
        is_paper=False,
        trailing_override_json=json.dumps({"mode": "ai_r_ratchet"}),
    )
    tsh.mark_partial_tp1_persisted(pos)
    assert tsh.is_partial_tp1_persisted(pos) is True
    parsed = json.loads(pos.trailing_override_json)
    assert parsed["mode"] == "ai_r_ratchet"
    assert parsed["partial_tp1_executed"] is True

    # Corrupt override safely replaced
    corrupt = SimpleNamespace(trailing_override_json="not-json")
    tsh.mark_partial_tp1_persisted(corrupt)
    assert tsh.is_partial_tp1_persisted(corrupt) is True

    # Restarted TrailingStopManager & ClientOrderEmulator MUST NOT re-fire partial TP1
    closed_calls: list[tuple[int, float]] = []

    async def _fake_close(ticket: int, lots: float | None = None, **_kw: object) -> dict[str, object]:
        closed_calls.append((ticket, float(lots or 0.0)))
        return {"success": True}

    exec_svc = MagicMock()
    exec_svc.close_position_by_ticket = _fake_close
    exec_svc.modify_position_sl = AsyncMock(return_value={"success": True})
    settings = {
        "trading": {
            "trailing_stop": {
                "enabled": True,
                "partial_tp_enabled": True,
                "partial_tp1_fraction": 0.60,
                "partial_tp1_atr_multiple": 1.0,
                "partial_tp1_be_buffer_atr": 0.05,
                "runner_tp2_atr_multiple": 2.25,
            }
        }
    }
    import monika.application.scheduler.trailing_stop_manager as tsm_mod

    tsm = TrailingStopManager(settings, execution_service=exec_svc)
    pos.volume = 0.40
    await tsh.process_config_partial_tp1(tsm_mod, tsm, pos, 2600.0, 2625.0, 2601.0, None, "", 20.0)

    emu = ClientOrderEmulator(execution_service=exec_svc, settings=settings)
    await emu.register_position(
        ticket=90099,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2600.0,
        current_sl=2601.0,
        atr=20.0,
        metadata={"volume": 0.40, "trailing_override_json": pos.trailing_override_json},
    )
    await emu.on_tick(
        TickPriceEvent(symbol="XAUUSD", bid=2625.0, ask=2625.4, last=2625.0, timestamp=datetime.now(timezone.utc))
    )
    assert closed_calls == []


@pytest.mark.asyncio
async def test_margin_guardian_no_spin_loop_when_degraded(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.scheduler.position_state_cache import get_position_state_cache

    calls = 0
    stop = asyncio.Event()

    async def _degraded_acct() -> dict[str, object]:
        nonlocal calls
        calls += 1
        return {"terminal_connected": False, "balance": 0.0, "equity": 0.0}

    cache = get_position_state_cache()
    cache.mark_symbol_open("XAUUSD")
    monkeypatch.setattr(margin_monitor, "AgentNotifier", lambda: MagicMock())

    agent = SimpleNamespace(
        shutdown_event=stop,
        _recovery_complete=asyncio.Event(),
        execution_service=SimpleNamespace(broker_adapter=SimpleNamespace(get_account_info=_degraded_acct), mt5=None),
    )
    agent._recovery_complete.set()
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(margin_monitor.run_margin_monitor(agent, poll_interval=5.0), timeout=0.2)
        assert calls == 1
    finally:
        cache.invalidate()
