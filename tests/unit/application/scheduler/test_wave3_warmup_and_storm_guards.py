"""Wave 3 tests: gap-aware OHLCV backfill, weekend catch-up, warmup barriers, chrono paper replay, misfire guards."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.agent.missions.mission_service import AutonomousMissionService
from monika.application.agent.monitors import paper_trade_monitor
from monika.application.analysis.memory import outcome_linker as ol_mod
from monika.application.analysis.memory.outcome_linker import OutcomeLinker
from monika.application.orchestrator.autonomous_executive_daemon import AutonomousExecutiveDaemon
from monika.application.scheduler import _trigger_evaluators as te
from monika.application.scheduler.cron_storage import cron_job_to_dto
from monika.application.scheduler.market_data_scheduler import MarketDataScheduler
from monika.application.scheduler.unified_cron_engine import UnifiedCronEngine
from monika.domain.entities.order_status import OrderStatus
from monika.domain.market.candle_ring_buffer import RingBufferHub
from monika.domain.ports.mission_store_port import (
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
)
from monika.infrastructure.database.models import Order, PriceOHLCV
from monika.infrastructure.database.repositories.cron_repository import SqlAlchemyCronRepository
from monika.infrastructure.database.repositories.terminal_store_repository import SqlAlchemyTerminalStoreRepository


def test_market_data_scheduler_gap_aware_counts() -> None:
    RingBufferHub.get_instance().clear_all()
    sched = MarketDataScheduler(
        {
            "trading": {
                "asset_universe": ["EURUSD", "XAUUSD"],
                "mt5": {"timeframes": ["M15", "H1", "H4", "D1", "W1"], "incremental_ohlcv_sync": True},
            }
        }
    )
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    # Without db_last_timestamps -> preserves exact 300 cold-start default
    _, base_counts = sched._compute_adaptive_counts(["EURUSD"], now)
    assert base_counts is not None and base_counts[("EURUSD", "M15")] == 300

    # With 5-day gap -> M15 expands to 500; with 14-day gap -> M15 expands to 1364 & H1 expands to 356
    db_5d = {("EURUSD", "M15"): now - timedelta(days=5)}
    _, c5 = sched._compute_adaptive_counts(["EURUSD"], now, db_last_timestamps=db_5d)
    assert c5 is not None and c5[("EURUSD", "M15")] == 500

    db_14d = {
        ("EURUSD", "M15"): now - timedelta(days=14),
        ("EURUSD", "H1"): now - timedelta(days=14),
    }
    _, c14 = sched._compute_adaptive_counts(["EURUSD"], now, db_last_timestamps=db_14d)
    assert c14 is not None and c14[("EURUSD", "M15")] == 1364 and c14[("EURUSD", "H1")] == 356

    # With 60-day gap -> clamped to per-TF cap (M15=1500, H1=750)
    db_60d = {
        ("EURUSD", "M15"): now - timedelta(days=60),
        ("EURUSD", "H1"): now - timedelta(days=60),
    }
    _, c60 = sched._compute_adaptive_counts(["EURUSD"], now, db_last_timestamps=db_60d)
    assert c60 is not None and c60[("EURUSD", "M15")] == 1500 and c60[("EURUSD", "H1")] == 750


@pytest.mark.asyncio
async def test_chronological_manual_paper_pending_order_replay_and_lookahead_guard(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(timezone.utc)
    # Order A created 3d ago, dipped below limit 2d ago -> MUST FILL
    ord_a = Order(
        client_order_id="w3_fill",
        symbol="XAUUSD",
        direction="buy",
        order_type="BUY_LIMIT",
        requested_volume=0.1,
        requested_price=2550.0,
        stop_loss=2520.0,
        take_profit=2620.0,
        status=OrderStatus.SUBMITTED,
        is_paper=True,
        created_at=now - timedelta(days=3),
        expiration_utc=now + timedelta(days=2),
    )
    # Order B created 1h ago, must NOT fill from 2d-old dip (zero look-ahead!)
    ord_b = Order(
        client_order_id="w3_nolookahead",
        symbol="EURUSD",
        direction="buy",
        order_type="BUY_LIMIT",
        requested_volume=0.1,
        requested_price=1.0800,
        stop_loss=1.0750,
        take_profit=1.0900,
        status=OrderStatus.SUBMITTED,
        is_paper=True,
        created_at=now - timedelta(hours=1),
        expiration_utc=now + timedelta(days=2),
    )
    db_session.add_all(
        [
            ord_a,
            ord_b,
            PriceOHLCV(
                symbol="XAUUSD",
                timeframe="M15",
                timestamp=now - timedelta(days=2),
                open=2560.0,
                high=2562.0,
                low=2545.0,
                close=2558.0,
                volume=100,
            ),
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="M15",
                timestamp=now - timedelta(days=2),
                open=1.0820,
                high=1.0830,
                low=1.0750,
                close=1.0810,
                volume=100,
            ),
        ]
    )
    await db_session.commit()

    term_repo = SqlAlchemyTerminalStoreRepository()
    from monika.infrastructure.database.repositories.paper_tracker_repository import (
        SqlAlchemyPaperTrackerRepository,
    )
    from monika.core import container as container_mod

    pt_repo = SqlAlchemyPaperTrackerRepository()
    orig_resolve = container_mod.resolve_port
    monkeypatch.setattr(
        container_mod,
        "resolve_port",
        lambda name, exp: (
            term_repo
            if name == "terminal_store"
            else (pt_repo if name == "paper_tracker_store" else orig_resolve(name, exp))
        ),
    )
    res = await paper_trade_monitor.evaluate_manual_paper_pending_orders(db_session)
    assert res["filled_count"] == 1
    await db_session.refresh(ord_a)
    await db_session.refresh(ord_b)
    assert ord_a.status == OrderStatus.FILLED
    assert ord_b.status == OrderStatus.SUBMITTED


@pytest.mark.asyncio
async def test_outcome_linker_defers_missing_whatif_and_expires_after_14d(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(timezone.utc)
    updates: list[dict[str, object]] = []
    rows = [
        # 5d old with empty window -> MUST defer (no update!)
        {
            "reflection": {"id": 1, "symbol": "XAUUSD", "decision": "BUY", "whatif_entry_price": 2600.0},
            "analysis": {
                "id": 10,
                "generated_at": now - timedelta(days=5),
                "price_24h_after": None,
                "stop_loss": 2580.0,
                "take_profit": 2650.0,
            },
        },
        # 20d old with empty window -> MUST expire_no_data
        {
            "reflection": {"id": 2, "symbol": "EURUSD", "decision": "SELL", "whatif_entry_price": 1.10},
            "analysis": {
                "id": 20,
                "generated_at": now - timedelta(days=20),
                "price_24h_after": None,
                "stop_loss": 1.11,
                "take_profit": 1.08,
            },
        },
    ]
    fake_mem = SimpleNamespace(
        get_pending_whatifs=AsyncMock(return_value=rows),
        update_reflection=AsyncMock(side_effect=lambda rid, upd, label="": updates.append({"id": rid, **upd})),
    )
    fake_ana = SimpleNamespace(get_ohlcv_bars_window=AsyncMock(return_value=[]))
    monkeypatch.setattr(ol_mod, "get_memory_store_port", lambda _s: fake_mem)
    monkeypatch.setattr(ol_mod, "get_analysis_data_port", lambda _s: fake_ana)

    linker = OutcomeLinker()
    await linker.process_paper_whatifs(MagicMock())
    assert len(updates) == 1
    assert updates[0]["id"] == 2 and updates[0]["status"] == "expired_no_data"


def test_cron_misfire_grace_skips_5d_overdue_and_fires_recent(tmp_path: Path) -> None:
    cron_db = tmp_path / "cron_w3.db"
    store = SqlAlchemyCronRepository()
    eng = UnifiedCronEngine(db_path=cron_db, cron_store=store, misfire_grace_seconds=3600.0)
    dispatched: list[str] = []
    eng.register_execution_callback(lambda job: dispatched.append(job.job_id))
    setattr(eng, "_deliver_job_output", lambda _job, _out: None)

    now = datetime.now(timezone.utc).timestamp()
    stale = eng.register_job("stale_5d", "every 1 day", "Stale audit")
    stale.next_run_at = now - 5 * 86400.0
    store.upsert_job(cron_job_to_dto(stale), db_path=cron_db)

    recent = eng.register_job("recent_2m", "every 1 day", "Recent audit")
    recent.next_run_at = now - 120.0
    store.upsert_job(cron_job_to_dto(recent), db_path=cron_db)

    eng._evaluate_due_jobs(async_dispatch=False)
    eng.close()
    assert dispatched == ["recent_2m"]


@pytest.mark.asyncio
async def test_stale_mission_directive_and_time_trigger_expiry() -> None:
    now = datetime.now(timezone.utc)
    # 1. Mission expired during 5d outage -> FAILED, NOT relaunched
    old_iso = (now - timedelta(days=5)).isoformat()
    stale_mission = MissionRecord(
        mission_id="msn_old",
        goal="Discover",
        goal_hash="h",
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=MissionStatus.RUNNING,
        origin_channel="telegram",
        origin_chat_id="1",
        budget=MissionBudgetPolicy(max_wall_clock_hours=2.0),
        created_at=old_iso,
        updated_at=old_iso,
    )
    fake_store = SimpleNamespace(
        list_recoverable_missions=AsyncMock(return_value=[stale_mission]),
        update_mission_state=AsyncMock(),
    )
    launched: list[str] = []
    svc = AutonomousMissionService(store=fake_store, runner=MagicMock())
    setattr(svc, "_launch_task", lambda mid: launched.append(mid))
    rec = await svc.recover_interrupted_missions(auto_launch=True)
    assert rec == [] and launched == []
    fake_store.update_mission_state.assert_awaited_once()

    # 2. Directive older than 24h -> failed, NOT nudged to pending
    updated_calls: list[dict[str, object]] = []
    fake_orch = SimpleNamespace(
        list_directives=AsyncMock(
            side_effect=lambda status, limit=30, tx_opener=None: (
                [
                    {
                        "directive_id": "d1",
                        "group_id": "g",
                        "target_role": "r",
                        "revision_count": 0,
                        "updated_at": old_iso,
                    }
                ]
                if status == "running"
                else []
            )
        ),
        update_directive_status=AsyncMock(side_effect=lambda **kw: updated_calls.append(kw)),
    )
    daemon = AutonomousExecutiveDaemon(settings={"autonomous_orchestrator": {"enabled": True}})
    esc = await daemon._supervise_stale_directives(fake_orch, now)
    assert esc == 1 and updated_calls[0]["status"] == "failed"

    # 3. Plain 'time' trigger overdue >24h -> expired; safety 'force_close' -> STILL True
    cond = {"fire_at": (now - timedelta(days=5)).isoformat()}
    assert te.check_time(SimpleNamespace(trigger_type="time", created_at=now - timedelta(days=5)), cond) == "expired"
    assert te.check_time(SimpleNamespace(trigger_type="force_close", created_at=now - timedelta(days=5)), cond) is True
