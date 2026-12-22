"""Unit tests for Commit 1 Wave 1B w1-safety-locks deliverables."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.monitors import drawdown_monitor as dm_mod
from monika.application.agent.turn_lease_manager import SymbolTurnLeaseManager
from monika.application.analysis.stages import _fundamental_brief_lock as brief_lock_mod
from monika.application.analysis.stages.fundamental_stage import FundamentalStage
from monika.application.execution.service._ticket_lock_bridge import (
    acquire_ticket_lock,
    resolve_shared_ticket_lock,
)
from monika.application.execution.service.emergency_manager import EmergencyManagerComponent
from monika.application.graph.nodes import fundamental_node as fnode_mod
from monika.application.scheduler import _guardian_threat_friday as friday_mod
from monika.application.scheduler import _news_responder as news_resp_mod
from monika.application.scheduler import _order_reconciler_helpers as orh_mod
from monika.application.scheduler import _trigger_actions as trigger_mod
from monika.application.scheduler import macro_brief_scheduler as mbs_mod
from monika.application.scheduler import order_reconciler as or_mod
from monika.application.scheduler import position_exit_reviewer as per_mod
from monika.application.scheduler import position_guardian as pg_mod
from monika.application.scheduler import post_release_analyzer as pra_mod
from monika.application.scheduler.position_supervisor import PositionSupervisor
from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
from monika.core.primitives.async_locks import get_shared_ticket_lock
from monika.core.risk.trailing_math import is_exempt_news_sl_modification


@asynccontextmanager
async def _fake_tx(sess: Any = None):
    yield sess if sess is not None else SimpleNamespace(commit=AsyncMock(), flush=AsyncMock())


# ---------------------------------------------------------------------------
# 1. DrawdownMonitor: DST rollover, realized+floating, mid-day boot, RPC errors, paper isolation
# ---------------------------------------------------------------------------


def test_drawdown_monitor_helpers_and_edge_cases() -> None:
    assert dm_mod._parse_finite_decimal(None) is None
    assert dm_mod._parse_finite_decimal(True) is None
    assert dm_mod._parse_finite_decimal("NaN") is None
    assert dm_mod._parse_finite_decimal("Infinity") is None
    assert dm_mod._parse_finite_decimal("bad") is None
    assert dm_mod._parse_finite_decimal("100.5") == Decimal("100.5")

    assert dm_mod._reconstruct_day_start_balance(Decimal("9800"), {"realized_daily_pnl": -200}) == Decimal("10000")
    assert dm_mod._reconstruct_day_start_balance(Decimal("100"), {"daily_realized_pnl": 500}) == Decimal("100")
    assert dm_mod._reconstruct_day_start_balance(Decimal("9800"), {}) == Decimal("9800")

    # Realized -2% (10000->9800) + floating -2.5% (9800->9550) => combined 4.5%
    combined = dm_mod._compute_combined_drawdown_pct(Decimal("9800"), Decimal("9550"), Decimal("10000"))
    assert combined == Decimal("4.5")

    paper_agent = SimpleNamespace(settings={"trading": {"paper_trading": {"enabled": True}}}, execution_service=None)
    assert dm_mod._is_paper_account_breach(paper_agent, {}) is True
    live_agent = SimpleNamespace(settings={"trading": {"paper_trading": {"enabled": False}}}, execution_service=None)
    assert dm_mod._is_paper_account_breach(live_agent, {"is_paper": True}) is True
    assert dm_mod._is_paper_account_breach(live_agent, {}) is False
    dry_agent = SimpleNamespace(
        settings={"trading": {"paper_trading": {"enabled": False}}},
        execution_service=SimpleNamespace(dry_run=True),
    )
    assert dm_mod._is_paper_account_breach(dry_agent, {}) is True


@pytest.mark.asyncio
async def test_drawdown_monitor_paper_halt_never_fires_live_kill_and_preserves_counter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kill_mock = AsyncMock()
    halt_paper_mock = AsyncMock()
    upserts: list[tuple[str, str]] = []
    bus_events: list[Any] = []

    class _Store:
        async def get_system_config_value(self, key: str) -> str | None:
            return None

        async def get_or_init_system_config(self, *, key: str, default_value: str, commit_label: str = "") -> str:
            upserts.append((key, default_value))
            return default_value

        async def upsert_system_config(self, *, key: str, value: str, commit_label: str = "") -> None:
            if key == "paper_trading_halted" and len(upserts) == 1:
                raise RuntimeError("persist err")
            upserts.append((key, value))

    monkeypatch.setattr("monika.core.container.resolve_port", lambda _name, _proto: _Store())

    responses: list[Any] = [
        # Cycle 1: realized -200, balance 9800 => reconstructed start = 10000; equity 9550 => 4.5% breach #1
        {"balance": 9800.0, "equity": 9550.0, "realized_daily_pnl": -200.0},
        # Cycle 2: transient RPC failure (None) — MUST preserve breach count = 1!
        None,
        # Cycle 3: exception — MUST preserve breach count = 1!
        RuntimeError("transient rpc"),
        # Cycle 4: breach #2 => paper-only halt, NEVER live kill_switch!
        {"balance": 9800.0, "equity": 9550.0, "realized_daily_pnl": -200.0},
    ]
    idx = {"i": 0}

    async def _probe() -> Any:
        val = responses[idx["i"]]
        idx["i"] += 1
        if isinstance(val, Exception):
            raise val
        return val

    shutdown = asyncio.Event()
    waits = {"n": 0}

    async def _step_wait(coro: Any, timeout: float | None = None) -> bool:
        coro.close()
        waits["n"] += 1
        if waits["n"] >= len(responses):
            shutdown.set()
            return True
        raise asyncio.TimeoutError()

    monkeypatch.setattr(dm_mod.asyncio, "wait_for", _step_wait)
    agent = SimpleNamespace(
        settings={"trading": {"paper_trading": {"enabled": True}, "risk": {"max_daily_drawdown_percent": 4.0}}},
        shutdown_event=shutdown,
        event_bus=SimpleNamespace(publish=AsyncMock(side_effect=lambda e: bus_events.append(e))),
        execution_service=SimpleNamespace(
            broker_adapter=SimpleNamespace(get_account_info=AsyncMock(side_effect=_probe)),
            mt5=None,
            kill_switch=kill_mock,
            halt_paper_trading=halt_paper_mock,
            dry_run=True,
        ),
    )
    await dm_mod.run_floating_drawdown_monitor(agent)

    assert kill_mock.await_count == 0
    assert halt_paper_mock.await_count == 1
    assert agent.paper_trading_halted is True
    assert any(k.startswith("mt5_balance_start_") and v == "10000.0" for k, v in upserts)
    assert any(getattr(e, "component", None) == "Paper_Account_Drawdown" for e in bus_events)


@pytest.mark.asyncio
async def test_drawdown_monitor_load_existing_start_balance() -> None:
    store = SimpleNamespace(
        get_system_config_value=AsyncMock(return_value="12500.0"),
        get_or_init_system_config=AsyncMock(return_value="9999.0"),
    )
    val = await dm_mod._load_or_init_start_balance(store, "mt5_balance_start_2026-12-22", Decimal("12000"), {})
    assert val == Decimal("12500.0")
    assert store.get_or_init_system_config.await_count == 0

    store_bad = SimpleNamespace(
        get_system_config_value=AsyncMock(return_value="0"),
        get_or_init_system_config=AsyncMock(return_value="bad"),
    )
    val2 = await dm_mod._load_or_init_start_balance(store_bad, "mt5_balance_start_2026-12-22", Decimal("12000"), {})
    assert val2 == Decimal("0")


# ---------------------------------------------------------------------------
# 2. Fundamental brief singleflight lock, freshness, MacroBriefScheduler & fundamental_node reuse
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fundamental_brief_lock_and_freshness_helpers() -> None:
    assert brief_lock_mod.resolve_brief_reuse_hours(None) == 2.0
    assert brief_lock_mod.resolve_brief_reuse_hours({"trading": {"schedule": {"brief_reuse_hours": 3.5}}}) == 3.5
    assert brief_lock_mod.resolve_brief_reuse_hours({"trading": {"brief_reuse_hours": 1.5}}) == 1.5
    assert brief_lock_mod.resolve_brief_reuse_hours({"schedule": {"brief_reuse_hours": 4.0}}) == 4.0
    assert brief_lock_mod.resolve_brief_reuse_hours({"schedule": {"brief_reuse_hours": "bad"}}) == 2.0
    assert brief_lock_mod.resolve_brief_reuse_hours({"schedule": {"brief_reuse_hours": -1.0}}) == 2.0

    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    assert brief_lock_mod.is_brief_fresh(None, 2.0, now=now) is False
    assert brief_lock_mod.is_brief_fresh({"generated_at": "bad"}, 2.0, now=now) is False
    assert brief_lock_mod.is_brief_fresh({"generated_at": 123}, 2.0, now=now) is False
    assert (
        brief_lock_mod.is_brief_fresh({"generated_at": (now + timedelta(hours=1)).isoformat()}, 2.0, now=now) is False
    )
    assert brief_lock_mod.is_brief_fresh({"generated_at": (now - timedelta(hours=1)).isoformat()}, 2.0, now=now) is True
    assert (
        brief_lock_mod.is_brief_fresh({"generated_at": (now - timedelta(hours=3)).isoformat()}, 2.0, now=now) is False
    )
    naive_dt = (now - timedelta(minutes=30)).replace(tzinfo=None)
    assert (
        brief_lock_mod.is_brief_fresh(SimpleNamespace(generated_at=naive_dt), 2.0, now=now.replace(tzinfo=None)) is True
    )
    assert brief_lock_mod.is_brief_fresh({"generated_at": now}, 0.0, now=now) is False

    # Singleflight lock serializes concurrent calls
    order: list[str] = []

    async def _worker(tag: str) -> None:
        async with brief_lock_mod.fundamental_brief_singleflight():
            order.append(f"start:{tag}")
            await asyncio.sleep(0.01)
            order.append(f"end:{tag}")

    await asyncio.gather(_worker("a"), _worker("b"))
    assert order in (["start:a", "end:a", "start:b", "end:b"], ["start:b", "end:b", "start:a", "end:a"])

    # open_short_tx yields caller session directly
    sentinel = object()
    async with brief_lock_mod.open_short_tx(sentinel) as s:
        assert s is sentinel


@pytest.mark.asyncio
async def test_macro_brief_scheduler_shares_singleflight_and_uses_no_write_tx_over_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tx_modes: list[bool] = []
    stage_sessions: list[Any] = []

    class _FakeStore:
        def open_tx(self, *, read_only: bool = False):
            tx_modes.append(read_only)
            return _fake_tx()

        async def is_ai_budget_paused(self, *, settings: Any, tx: Any) -> bool:
            return False

        async def log_activity(self, **_kw: Any) -> None:
            return None

    async def _fake_run(session: Any, *, forced: bool = False) -> dict[str, Any]:
        stage_sessions.append(session)
        return {"success": True, "brief_id": 7}

    stage = SimpleNamespace(run=AsyncMock(side_effect=_fake_run))
    sched = mbs_mod.MacroBriefScheduler(
        {"trading": {"ai_engine": "macro_regime_council", "schedule": {"brief_reuse_hours": 2.0}}},
        fundamental_stage=stage,
    )
    assert sched._brief_lock is brief_lock_mod.get_fundamental_brief_lock()
    monkeypatch.setattr(mbs_mod, "_market_store", lambda: _FakeStore())
    monkeypatch.setattr(
        "monika.application.services.agent_room_service.AgentRoomService.emit_domain_report_safe",
        AsyncMock(),
    )
    res = await sched.run_once(forced=True, trigger="unit")
    assert res["success"] is True
    assert stage_sessions == [None]
    assert tx_modes[0] is True  # budget check read-only, closed before stage.run!


@pytest.mark.asyncio
async def test_fundamental_node_reuses_fresh_brief(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    fresh_brief = SimpleNamespace(
        id=42,
        generated_at=now - timedelta(minutes=30),
        confidence=0.75,
        risk_sentiment="risk_on",
        structured_json=None,
    )
    fake_store = SimpleNamespace(
        get_latest_fundamental_brief=AsyncMock(return_value=fresh_brief),
        open_tx=lambda **_kw: _fake_tx(),
    )
    monkeypatch.setattr(fnode_mod, "_graph_store", lambda: fake_store)
    monkeypatch.setattr(fnode_mod.clock, "now", lambda: now)

    stage = SimpleNamespace(run=AsyncMock())
    scheduler = SimpleNamespace(
        settings={"trading": {"schedule": {"brief_reuse_hours": 2.0}}},
        fundamental_stage=stage,
        should_skip_full_cycle=AsyncMock(return_value=(False, "")),
        asset_universe=["EURUSD"],
    )

    class _FakeSSVP:
        def __init__(self, settings: Any = None) -> None:
            self.settings = settings

        async def check_pre_stage2_sync(self, *_a: Any):
            return True, 0.1, "ok"

    monkeypatch.setattr("monika.application.protocol.ssvp_coordinator.SSVPCoordinator", _FakeSSVP)

    out = await fnode_mod.fundamental_analysis_node(
        {"summary": {}},
        config={"configurable": {"scheduler": scheduler, "forced": False}},
    )
    assert stage.run.await_count == 0
    assert out["brief_id"] == 42
    assert out["summary"]["fundamental"]["success"] is True


# ---------------------------------------------------------------------------
# 3. SymbolTurnLeaseManager track_mode + TriggerActions + PostReleaseAnalyzer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_lease_manager_track_mode_isolation() -> None:
    SymbolTurnLeaseManager.reset()
    mgr = SymbolTurnLeaseManager.get_instance()
    assert await mgr.acquire_lease("EUR/USD", holder_id="ai_1", track_mode="ai") is True
    # Quant track on same symbol does NOT collide with AI track
    assert await mgr.acquire_lease("EURUSD", holder_id="quant_1", track_mode="quant") is True
    # Second AI holder IS denied
    assert await mgr.acquire_lease("EURUSD", holder_id="ai_2", track_mode="ai") is False
    assert await mgr.is_symbol_leased("EURUSD", track_mode="ai") is True
    assert await mgr.get_lease_holder("EURUSD", track_mode="quant") == "quant_1"
    assert await mgr.get_lease_holder("GBPUSD", track_mode="ai") is None

    harness = SimpleNamespace(enqueue_steering=lambda **_kw: None)
    assert await mgr.attach_harness("EURUSD", "ai_1", harness, track_mode="ai") is True
    assert await mgr.attach_harness_for_symbol("EURUSD", harness, track_mode="quant") is True
    assert await mgr.coalesce_event("EURUSD", "shock", sender="test", track_mode="ai") is True
    assert await mgr.release_lease("EURUSD", "ai_1", track_mode="ai") is True
    assert await mgr.is_symbol_leased("EURUSD", track_mode="ai") is False
    assert await mgr.is_symbol_leased("EURUSD", track_mode="quant") is True
    assert await mgr.release_lease("EURUSD", "quant_1", track_mode="quant") is True
    SymbolTurnLeaseManager.reset()


@pytest.mark.asyncio
async def test_post_release_analyzer_acquires_and_releases_leases(monkeypatch: pytest.MonkeyPatch) -> None:
    SymbolTurnLeaseManager.reset()
    mgr = SymbolTurnLeaseManager.get_instance()
    # Pre-lease EURUSD on AI track; GBPUSD remains free
    assert await mgr.acquire_lease("EURUSD", holder_id="busy_ai", track_mode="ai") is True

    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda _name, _proto: SimpleNamespace(open_tx=lambda **_kw: _fake_tx()),
    )

    run_all_mock = AsyncMock(return_value={"GBPUSD": {"decision": "hold"}})
    analyzer = pra_mod.PostReleaseAnalyzer(
        settings={"trading": {"decision_mode": "ai_only", "auto_execute": False}},
        per_asset_stage=SimpleNamespace(run_all=run_all_mock),
    )
    await analyzer._do_targeted_reanalysis(["EURUSD", "GBPUSD"], "CPI release", [])

    assert run_all_mock.await_count == 1
    assert run_all_mock.await_args.kwargs["symbols"] == ["GBPUSD"]
    assert await mgr.is_symbol_leased("GBPUSD", track_mode="ai") is False
    assert await mgr.is_symbol_leased("EURUSD", track_mode="ai") is True
    SymbolTurnLeaseManager.reset()


@pytest.mark.asyncio
async def test_post_release_analyzer_skips_when_all_symbols_leased(monkeypatch: pytest.MonkeyPatch) -> None:
    SymbolTurnLeaseManager.reset()
    mgr = SymbolTurnLeaseManager.get_instance()
    await mgr.acquire_lease("EURUSD", holder_id="busy_ai", track_mode="ai")
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda _name, _proto: SimpleNamespace(open_tx=lambda **_kw: _fake_tx()),
    )
    run_all_mock = AsyncMock()
    analyzer = pra_mod.PostReleaseAnalyzer(
        settings={"trading": {"decision_mode": "ai_only"}},
        per_asset_stage=SimpleNamespace(run_all=run_all_mock),
    )
    await analyzer._do_targeted_reanalysis(["EURUSD"], "NFP", [])
    assert run_all_mock.await_count == 0
    SymbolTurnLeaseManager.reset()


# ---------------------------------------------------------------------------
# 4. Ticket locks, OrderReconciler retry + no pnl=None CAS, PositionGuardian live guard,
#    TrailingStopManager sleeve_exit_engine_enabled, _news_responder digits, d1_atr_trail
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ticket_lock_bridge_namespaces_live_vs_paper() -> None:
    live_lk = resolve_shared_ticket_lock(12345, is_paper=False)
    paper_lk = resolve_shared_ticket_lock(12345, is_paper=True)
    assert live_lk is get_shared_ticket_lock(12345, is_paper=False)
    assert paper_lk is get_shared_ticket_lock(12345, is_paper=True)
    assert live_lk is not paper_lk

    em = EmergencyManagerComponent()
    assert em.get_ticket_lock(12345, is_paper=False) is live_lk
    assert em.get_ticket_lock(12345, is_paper=True) is paper_lk

    async with acquire_ticket_lock(em, 12345, is_paper=True):
        assert paper_lk.locked() is True
        assert live_lk.locked() is False
    # Service without get_ticket_lock falls back cleanly to shared lock
    async with acquire_ticket_lock(SimpleNamespace(), 12345, is_paper=False):
        assert live_lk.locked() is True
    # Legacy service whose get_ticket_lock lacks is_paper param
    legacy_lk = asyncio.Lock()
    async with acquire_ticket_lock(SimpleNamespace(get_ticket_lock=lambda _t: legacy_lk), 12345):
        assert legacy_lk.locked() is True


@pytest.mark.asyncio
async def test_order_reconciler_retries_empty_deals_and_skips_pnl_none_cas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"n": 0}

    async def _get_deals(_ticket: int) -> list[dict[str, Any]]:
        calls["n"] += 1
        return [] if calls["n"] < 3 else [{"profit": 42.5, "price": 1.1, "reason": 4}]

    rec = or_mod.OrderReconciler(
        settings={},
        broker_adapter=SimpleNamespace(
            get_deal_history=AsyncMock(side_effect=_get_deals),
            get_account_info=AsyncMock(return_value={"equity": 10042.5}),
        ),
    )
    deals = await or_mod.fetch_close_deals_with_retry(rec, 999, retry_delay_seconds=0.0)
    assert calls["n"] == 3
    assert len(deals) == 1
    assert await or_mod.fetch_broker_equity(rec) == 10042.5

    # When deals stay empty after 3 retries, reconcile_positions closes via CAS with unreconciled_missing_deal
    # and skips RiskState PnL mutation + learning ingestion (pnl=None)
    gate_mock = SimpleNamespace(update_risk_state=AsyncMock())
    empty_rec = or_mod.OrderReconciler(
        settings={},
        broker_adapter=SimpleNamespace(
            get_deal_history=AsyncMock(return_value=[]),
            get_account_info=AsyncMock(return_value={"equity": 10000.0}),
        ),
        execution_service=SimpleNamespace(gate=gate_mock),
    )
    claim_mock = AsyncMock(return_value=True)
    db_pos = SimpleNamespace(
        id=1,
        mt5_ticket=777,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        analysis_id=None,
        is_paper=False,
        status="open",
        pnl=None,
        opened_at=datetime.now(UTC) - timedelta(hours=1),
        closed_at=None,
        accounting_status=None,
        exit_reason=None,
        pair_group_id=None,
        sl=1.0,
        tp=1.2,
        volume=0.1,
    )
    fake_store = SimpleNamespace(
        list_positions_by_status=AsyncMock(return_value=[db_pos]),
        claim_position_closed=claim_mock,
        has_trade_outcome_for_position=AsyncMock(return_value=True),
    )
    monkeypatch.setattr(or_mod, "_trade_store", lambda: fake_store)
    stats = await orh_mod.reconcile_positions(empty_rec, SimpleNamespace(), [])
    assert claim_mock.await_count == 1
    assert claim_mock.await_args.kwargs["accounting_status"] == "unreconciled_missing_deal"
    assert gate_mock.update_risk_state.await_count == 0
    assert stats["positions_closed"] == 1
    assert db_pos.accounting_status == "unreconciled_missing_deal"
    assert db_pos.status == "closed"


@pytest.mark.asyncio
async def test_guardian_friday_and_exit_reviewer_protect_live_when_paper_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    friday_dt = datetime(2026, 12, 25, 20, 30, tzinfo=UTC)
    monkeypatch.setattr(pg_mod.clock, "now", lambda: friday_dt)
    live_pos = SimpleNamespace(
        id=10,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.1,
        sl=1.09,
        tp=1.12,
        mt5_ticket=555,
        is_paper=False,
        trailing_override_json=None,
    )
    seen_kwargs: list[dict[str, Any]] = []

    async def _list_pos(**kw: Any) -> list[Any]:
        seen_kwargs.append(dict(kw))
        return [live_pos]

    fake_store = SimpleNamespace(
        list_positions_by_status=AsyncMock(side_effect=_list_pos),
        log_activity=AsyncMock(),
    )
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda _name, _proto: SimpleNamespace(
            send_critical=AsyncMock(), send_warning=AsyncMock(), send_info=AsyncMock()
        ),
    )
    monkeypatch.setattr(pg_mod, "_trade_store", lambda: fake_store)
    monkeypatch.setattr(pg_mod, "get_session", lambda **_kw: _fake_tx())
    guardian = SimpleNamespace(
        settings={"trading": {"paper_trading": {"enabled": True}, "weekend_management": {"strategy": "alert_only"}}},
        execution_service=None,
    )
    res = await friday_mod.check_friday_close_protection(guardian)
    assert res.get("skipped") is not True
    assert "is_paper" not in seen_kwargs[0]  # Queried ALL open positions including live!

    # PositionExitReviewer also queries ALL open positions when paper_trading.enabled is True
    reviewer_kwargs: list[dict[str, Any]] = []

    async def _list_open(**kw: Any) -> list[Any]:
        reviewer_kwargs.append(dict(kw))
        return []

    monkeypatch.setattr(
        per_mod, "_risk_store", lambda: SimpleNamespace(list_open_positions=AsyncMock(side_effect=_list_open))
    )
    monkeypatch.setattr(per_mod, "get_session", lambda **_kw: _fake_tx())
    reviewer = per_mod.PositionExitReviewer(settings={"trading": {"paper_trading": {"enabled": True}}})
    await reviewer.review_open_positions()
    assert "is_paper" not in reviewer_kwargs[0]


@pytest.mark.asyncio
async def test_guardian_alerted_events_ttl_and_persistence(monkeypatch: pytest.MonkeyPatch) -> None:
    persisted: dict[str, str] = {}

    class _RtStore:
        async def get_system_config_value(self, key: str) -> str | None:
            return persisted.get(key)

        async def upsert_system_config(self, *, key: str, value: str, commit_label: str = "") -> None:
            persisted[key] = value

    monkeypatch.setattr("monika.core.container.resolve_port", lambda _name, _proto: _RtStore())
    g1 = pg_mod.PositionGuardian(settings={"trading": {"position_guardian": {"enabled": True}}})
    await g1._record_alerted_event((101, 5))
    assert (101, 5) in g1._alerted_position_events
    assert "position_guardian_alerted_events" in persisted

    # Inject one expired (>24h) entry and verify hydrate prunes it
    rows = json.loads(persisted["position_guardian_alerted_events"])
    rows.append([999, 1, 0.0])
    persisted["position_guardian_alerted_events"] = json.dumps(rows)

    g2 = pg_mod.PositionGuardian(settings={"trading": {"position_guardian": {"enabled": True}}})
    await g2._hydrate_alerted_events()
    assert (101, 5) in g2._alerted_position_events
    assert (999, 1) not in g2._alerted_position_events


def test_trailing_stop_sleeve_exit_separation_and_d1_atr_trail_exemption() -> None:
    assert is_exempt_news_sl_modification({"mode": "d1_atr_trail"}) is True

    tsm = TrailingStopManager(
        settings={"trading": {"trailing_stop": {"enabled": False, "sleeve_exit_engine_enabled": True}}},
        execution_service=SimpleNamespace(),
    )
    assert tsm.enabled is False
    assert tsm.sleeve_exit_engine_enabled is True

    sup = PositionSupervisor(
        mt5_client=None,
        settings={"trading": {"trailing_stop": {"enabled": False, "sleeve_exit_engine_enabled": True}}},
    )
    assert sup.trailing_stop_enabled is False
    assert sup.sleeve_exit_engine_enabled is True


@pytest.mark.asyncio
async def test_news_responder_uses_instrument_spec_digits(monkeypatch: pytest.MonkeyPatch) -> None:
    modified: list[dict[str, Any]] = []
    pos = SimpleNamespace(
        symbol="USDJPY",
        ticket=321,
        direction="buy",
        entry_price=150.0,
        sl=149.0,
        tp=152.0,
        current_price=151.0,
        trailing_override_json=None,
        source_strategy_id=None,
        decision_source=None,
    )
    from monika.application.scheduler import news_watcher as nw_mod

    monkeypatch.setattr(
        nw_mod,
        "_market_store",
        lambda: SimpleNamespace(list_open_positions_for_symbols=AsyncMock(return_value=[pos])),
    )
    monkeypatch.setattr(nw_mod, "get_session", lambda **_kw: _fake_tx())
    watcher = SimpleNamespace(
        _execution_service=SimpleNamespace(
            get_current_price=AsyncMock(return_value=151.0),
            mt5=None,
            modify_position_sl_tp=AsyncMock(side_effect=lambda **kw: modified.append(kw)),
        )
    )
    await news_resp_mod.tighten_sl_on_breaking_news(watcher, ["USDJPY"])
    assert len(modified) == 1
    assert modified[0]["sl"] == 150.02


@pytest.mark.asyncio
async def test_fundamental_stage_singleflight_patch_and_trigger_lease_skip() -> None:
    stage = FundamentalStage.__new__(FundamentalStage)
    stage.settings = {}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.application.analysis.stages.fundamental_fallback.patch_brief",
            AsyncMock(return_value=SimpleNamespace(id=9)),
        )
        out = await stage.patch_brief(SimpleNamespace(), catalyst_text="CPI hot")
        assert out.id == 9

    # Trigger actions skips duplicate reanalysis when AI lease is already held
    SymbolTurnLeaseManager.reset()
    mgr = SymbolTurnLeaseManager.get_instance()
    await mgr.acquire_lease("EURUSD", holder_id="existing_ai", track_mode="ai")
    run_one = AsyncMock()
    checker = SimpleNamespace(
        settings={"trading": {"decision_mode": "ai_only", "auto_execute": False}},
        _per_asset=SimpleNamespace(run_one=run_one),
        _execution_service=None,
        _cycle_scheduler=None,
    )
    trigger = SimpleNamespace(id=55, symbol="EURUSD", trigger_type="price", condition_json={}, asset_analysis_id=1)
    await trigger_mod.dispatch_fired_trigger_actions(checker, trigger, "EURUSD", SimpleNamespace(), [])
    assert run_one.await_count == 0
    SymbolTurnLeaseManager.reset()


@pytest.mark.asyncio
async def test_commit1_safety_helper_branches_100(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover remaining branches in _fundamental_brief_lock, _ticket_lock_bridge, and drawdown_monitor."""

    @asynccontextmanager
    async def _fake_scope():
        yield "scoped_tx"

    monkeypatch.setattr(brief_lock_mod, "get_db_session_scope", _fake_scope)
    async with brief_lock_mod.open_short_tx(None) as tx:
        assert tx == "scoped_tx"
    assert brief_lock_mod.resolve_brief_reuse_hours({"schedule": "invalid"}) == 2.0
    assert brief_lock_mod.resolve_brief_reuse_hours({"schedule": {"brief_reuse_hours": 3.5}}) == 3.5

    # _ticket_lock_bridge: getter raising RuntimeError + getter returning coroutine
    def _bad_getter(_ticket: int) -> object:
        raise RuntimeError("boom")

    async def _coro_getter(_ticket: int) -> object:
        return None

    async with acquire_ticket_lock(SimpleNamespace(get_ticket_lock=_bad_getter), 501, is_paper=True):
        pass
    async with acquire_ticket_lock(SimpleNamespace(get_ticket_lock=_coro_getter), 502, is_paper=False):
        pass

    # drawdown_monitor _trigger_breach_halt: sync halt fn, None store, failing upsert, read-only agent
    called: list[str] = []

    class _FrozenAgent:
        __slots__ = ("event_bus", "execution_service", "settings")

        def __init__(self, exec_svc: object) -> None:
            self.execution_service = exec_svc
            self.settings = {"trading": {"paper_trading": {"enabled": True}}}
            self.event_bus = None

    frozen_sync = _FrozenAgent(SimpleNamespace(halt_paper_trading=lambda *, reason: called.append(reason)))
    await dm_mod._trigger_breach_halt(frozen_sync, {"is_paper": True}, "sync_halt", None)
    assert called == ["sync_halt"]

    failing_store = SimpleNamespace(upsert_system_config=AsyncMock(side_effect=RuntimeError("db down")))
    frozen_no_fn = _FrozenAgent(SimpleNamespace(dry_run=True))
    await dm_mod._trigger_breach_halt(frozen_no_fn, {"is_paper": True}, "store_fail", failing_store)
    assert failing_store.upsert_system_config.await_count == 1
