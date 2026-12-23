"""Tests for Commit 3 Batch 3B-1 Slice A: dual-track hybrid budgets & per-track FR-5.3 anti-spoofing."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.application.execution.service.executors._analysis_preflight_checks import (
    run_preflight_eligibility_checks,
)
from monika.application.scheduler import cycle_scheduler as cs_mod
from monika.application.scheduler.cycle_scheduler import CycleScheduler
from monika.application.services.config_management_service import ConfigManagementService
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.domain.risk.evaluators._daily_heat_checks import (
    check_daily_new_entry_heat,
    clear_daily_heat_reservations,
    release_daily_heat_reservation,
)
from monika.domain.risk.evaluators.dual_track import (
    LEGACY_BLOCKED_KEY,
    TRACK_AI,
    TRACK_QUANT,
    check_hybrid_concurrent,
    check_hybrid_daily_trades,
    classify_track,
    count_track_entries,
    count_verified_pnl_rows,
    evaluate_sleeve_readiness,
    evaluate_track_limit,
    graduation_tracks,
    hybrid_track,
    is_hybrid_mode,
    per_sleeve_min_sample,
    scoped_blocked_key,
    track_cap_configured,
)
from monika.domain.risk.evaluators.execution_checks import RiskExecutionChecks
from monika.infrastructure.database.models import Base, Order, OrderStatus, PaperTradeRecord, Position
from monika.infrastructure.database.repositories._paper_graduation_predicates import (
    paper_scope_predicates,
    track_predicate,
    verified_closed_predicates,
)
from monika.infrastructure.database.repositories._risk_daily_heat_query import query_daily_new_entry_heat_pct
from monika.infrastructure.database.repositories.execution_order_store_repository import (
    SqlAlchemyExecutionOrderStoreRepository,
)
from monika.infrastructure.database.repositories.service_operator_store_repository import (
    SqlAlchemyServiceOperatorStoreRepository,
)


def _hf9_settings(decision_mode: str = "hybrid") -> dict:
    return {
        "trading": {
            "decision_mode": decision_mode,
            "strategy_profile": "hyper_fortress_9",
            "auto_execute": True,
            "min_paper_trades_before_live": 50,
            "min_paper_win_rate_pct": 55.0,
            "risk": {
                "max_concurrent_positions": 28,
                "quant_max_concurrent": 24,
                "ai_council_max_concurrent": 4,
                "max_daily_new_entry_heat_pct": 8.5,
                "quant_daily_new_entry_heat_pct": 6.5,
                "ai_daily_new_entry_heat_pct": 2.0,
                "max_daily_trades": 35,
                "quant_max_daily_trades": 30,
                "ai_max_daily_trades": 5,
                "max_single_trade_risk_pct": 1.85,
                "ai_council_risk_percent_per_trade": 0.90,
            },
        }
    }


def _sizing(risk_pct: float = 0.9) -> SimpleNamespace:
    return SimpleNamespace(risk_percent=risk_pct, metadata={})


class _DummyEvaluator:
    def __init__(self, settings: dict, repo: object, max_concurrent: int = 28) -> None:
        self._settings = settings
        self._repo = repo
        self._host_obj = SimpleNamespace(
            settings=settings,
            max_concurrent=max_concurrent,
            max_daily_new_entry_heat_pct=settings["trading"]["risk"].get("max_daily_new_entry_heat_pct"),
        )

    def _host(self) -> SimpleNamespace:
        return self._host_obj

    def _host_settings(self) -> dict:
        return self._settings

    def _resolve_risk_provider(self, _session: object) -> object:
        return self._repo

    def _resolve_is_paper(self, is_paper: bool | None) -> bool:
        return True if is_paper is None else bool(is_paper)


def _exec_checks(settings: dict, repo: object, max_concurrent: int = 28) -> RiskExecutionChecks:
    ev = RiskExecutionChecks.__new__(RiskExecutionChecks)
    host = SimpleNamespace(settings=settings, max_concurrent=max_concurrent, risk_repo=repo)
    ev.gate = host
    ev._host = lambda: host
    ev._host_settings = lambda: settings
    ev._resolve_risk_provider = lambda _s: repo
    ev._resolve_is_paper = lambda p: True if p is None else bool(p)
    return ev


@pytest.fixture
async def mem_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with maker() as sess:
        yield sess
    await engine.dispose()


def test_dual_track_pure_helpers_full_branches() -> None:
    assert classify_track(None, "edge_registry") == TRACK_QUANT
    assert classify_track("connors_rsi2_equity", "manual") == TRACK_QUANT
    assert classify_track("ai_confluence", "llm_debate") == TRACK_AI
    assert classify_track("macro_regime_council", None) == TRACK_AI

    hybrid = _hf9_settings("hybrid")
    assert is_hybrid_mode(hybrid) is True
    assert is_hybrid_mode(None) is False
    assert is_hybrid_mode(_hf9_settings("quant_profile")) is False
    assert hybrid_track(hybrid, None, None) is None
    assert hybrid_track(_hf9_settings("ai_only"), "connors_rsi2_equity", "edge_registry") is None
    assert hybrid_track(hybrid, "connors_rsi2_equity", "edge_registry") == TRACK_QUANT
    assert hybrid_track(hybrid, "ai_confluence", "llm_debate") == TRACK_AI

    assert track_cap_configured(hybrid["trading"]["risk"], TRACK_QUANT, "concurrent") is True
    assert track_cap_configured(None, TRACK_QUANT, "concurrent") is False
    assert evaluate_track_limit({}, TRACK_QUANT, "concurrent", 5, 1) == (True, "quant_concurrent_budget_unconfigured")
    ok_bad, msg_bad = evaluate_track_limit({"quant_max_concurrent": "bad"}, TRACK_QUANT, "concurrent", 1, 1)
    assert not ok_bad and "unverifiable" in msg_bad
    ok_bool, _ = evaluate_track_limit({"quant_max_concurrent": True}, TRACK_QUANT, "concurrent", 1, 1)
    assert not ok_bool
    ok_neg, _ = evaluate_track_limit({"quant_max_concurrent": 24}, TRACK_QUANT, "concurrent", -1, 1)
    assert not ok_neg
    ok_cap, msg_cap = evaluate_track_limit({"quant_max_concurrent": 24}, TRACK_QUANT, "concurrent", Decimal("24"), 1)
    assert not ok_cap and "exceeded" in msg_cap
    ok_pass, msg_pass = evaluate_track_limit({"quant_max_concurrent": 24}, TRACK_QUANT, "concurrent", 23, 1)
    assert ok_pass and msg_pass == "quant_concurrent=24/24"

    rows = [
        {"strategy_id": "connors_rsi2_equity", "decision_source": "edge_registry"},
        SimpleNamespace(source_strategy_id="ai_confluence", decision_source="llm_debate"),
    ]
    assert count_track_entries(rows, TRACK_QUANT) == 1
    assert count_track_entries(rows, TRACK_AI) == 1

    assert per_sleeve_min_sample(0) == 0
    assert per_sleeve_min_sample(50) == 5
    assert per_sleeve_min_sample(10) == 3
    assert evaluate_sleeve_readiness(4, 50, "equity_gap_fade_bear_short")[0] is False
    assert evaluate_sleeve_readiness(5, 50, "equity_gap_fade_bear_short")[0] is True

    assert graduation_tracks(hybrid) == (TRACK_QUANT, TRACK_AI)
    assert graduation_tracks(_hf9_settings("quant_profile")) == ()
    assert scoped_blocked_key(None) == LEGACY_BLOCKED_KEY
    assert scoped_blocked_key(TRACK_QUANT) == "auto_execute_paper_blocked:quant"
    assert scoped_blocked_key(TRACK_AI) == "auto_execute_paper_blocked:ai"

    assert count_verified_pnl_rows(
        [(10.0, 1.5), (10.0, math.nan), (10.0, math.inf), (math.nan, None), (10.0, None), (-5.0, -0.5)]
    ) == (3, 2)

    assert check_hybrid_concurrent(None, rows, source_strategy_id="ai_confluence", decision_source="llm_debate")[0]
    assert check_hybrid_concurrent(
        hybrid, rows, source_strategy_id="connors_rsi2_equity", decision_source="edge_registry"
    )[0]
    ai_only_check = _hf9_settings("ai_only")
    assert check_hybrid_concurrent(
        ai_only_check, rows * 5, source_strategy_id="ai_confluence", decision_source="llm_debate"
    ) == (True, "hybrid_concurrent_na")


def test_apply_profile_hyper_fortress_9_preserves_dual_track_keys(tmp_path: Path) -> None:
    cfg_path = tmp_path / "settings.yaml"
    written = StrategyProfileService.apply_profile("hyper_fortress_9", target_path=cfg_path, publish_reload=False)
    assert written == cfg_path
    text = cfg_path.read_text(encoding="utf-8")
    for expected in (
        "quant_max_concurrent: 24",
        "ai_council_max_concurrent: 4",
        "quant_daily_new_entry_heat_pct: 6.5",
        "ai_daily_new_entry_heat_pct: 2.0",
        "quant_max_daily_trades: 30",
        "ai_max_daily_trades: 5",
        "max_single_trade_risk_pct: 1.85",
        "ai_council_risk_percent_per_trade: 0.9",
    ):
        assert expected in text


async def test_hybrid_concurrent_trades_and_heat_hard_partitions() -> None:
    clear_daily_heat_reservations()
    hybrid = _hf9_settings("hybrid")
    quant_only = _hf9_settings("quant_profile")
    ai_only = _hf9_settings("ai_only")

    quant_pos = [{"source_strategy_id": "connors_rsi2_equity", "decision_source": "edge_registry"}] * 24
    ai_pos = [{"source_strategy_id": "ai_confluence", "decision_source": "llm_debate"}] * 4
    repo = SimpleNamespace(
        count_daily_positions_and_paper_trades=AsyncMock(
            side_effect=lambda **_kw: (0, 30) if _kw.get("track") == "quant" else (0, 5)
        ),
        get_daily_new_entry_heat_pct=AsyncMock(
            side_effect=lambda **_kw: 6.0 if _kw.get("track") == "quant" else (1.5 if _kw.get("track") == "ai" else 7.5)
        ),
        get_active_exposure_snapshot=AsyncMock(return_value={"open_count": 24, "pending_count": 0, "pending_rows": []}),
        get_open_positions_detailed=AsyncMock(return_value=quant_pos),
    )
    ev = _exec_checks(hybrid, repo)
    # Hybrid concurrent: quant blocked at 24/24, AI allowed (0/4)
    ok_q, reason_q = await ev.check_max_positions(
        None,
        simulated_positions=quant_pos,
        symbol="AAPL",
        source_strategy_id="connors_rsi2_equity",
        decision_source="edge_registry",
    )
    assert not ok_q and "quant track concurrent" in reason_q
    ok_a, _ = await ev.check_max_positions(
        None,
        simulated_positions=quant_pos,
        symbol="EURUSD",
        source_strategy_id="ai_confluence",
        decision_source="llm_debate",
    )
    assert ok_a
    # Live DB path
    ok_ql, _ = await ev.check_max_positions(
        None, is_paper=True, symbol="AAPL", source_strategy_id="connors_rsi2_equity", decision_source="edge_registry"
    )
    assert not ok_ql
    # AI capped at 4/4 even when global < 28
    ok_ac, reason_ac = await ev.check_max_positions(
        None,
        simulated_positions=ai_pos,
        symbol="EURUSD",
        source_strategy_id="ai_confluence",
        decision_source="llm_debate",
    )
    assert not ok_ac and "ai track concurrent" in reason_ac
    # Pass-through in quant_profile / ai_only
    ev_qp = _exec_checks(quant_only, repo)
    assert (
        await ev_qp.check_max_positions(
            None,
            simulated_positions=quant_pos,
            symbol="AAPL",
            source_strategy_id="connors_rsi2_equity",
            decision_source="edge_registry",
        )
    )[0]
    ev_ai = _exec_checks(ai_only, repo)
    ai_only_ok, ai_only_reason = await ev_ai.check_max_positions(
        None,
        simulated_positions=ai_pos,
        symbol="EURUSD",
        source_strategy_id="ai_confluence",
        decision_source="llm_debate",
    )
    assert "ai track concurrent" not in ai_only_reason
    assert ai_only_ok is False or "ai track concurrent" not in ai_only_reason

    # Daily trades hard partition in hybrid vs pass-through in non-hybrid
    repo.count_daily_positions_and_paper_trades = AsyncMock(
        side_effect=lambda **_kw: (0, 30) if _kw.get("track") == "quant" else (0, 5 if _kw.get("track") == "ai" else 20)
    )
    ok_dt_q, r_dt_q = await ev.check_daily_trade_count(
        None, is_paper=True, source_strategy_id="connors_rsi2_equity", decision_source="edge_registry"
    )
    assert not ok_dt_q and "quant track trades" in r_dt_q
    ok_dt_a, r_dt_a = await ev.check_daily_trade_count(
        None, is_paper=True, source_strategy_id="ai_confluence", decision_source="llm_debate"
    )
    assert not ok_dt_a and "ai track trades" in r_dt_a
    assert (
        await check_hybrid_daily_trades(
            repo,
            None,
            quant_only,
            is_paper=True,
            today_start=None,
            today_end=None,
            source_strategy_id="connors_rsi2_equity",
            decision_source="edge_registry",
        )
    )[0]
    # Hybrid daily trades: global ceiling hit (35/35) AND per-track pass (10/30)
    repo.count_daily_positions_and_paper_trades = AsyncMock(return_value=(0, 35))
    ok_gl, reason_gl = await check_hybrid_daily_trades(
        repo,
        None,
        hybrid,
        is_paper=True,
        today_start=None,
        today_end=None,
        source_strategy_id="connors_rsi2_equity",
        decision_source="edge_registry",
    )
    assert not ok_gl and "35/35" in reason_gl
    repo.count_daily_positions_and_paper_trades = AsyncMock(return_value=(0, 10))
    ok_hp, reason_hp = await check_hybrid_daily_trades(
        repo,
        None,
        hybrid,
        is_paper=True,
        today_start=None,
        today_end=None,
        source_strategy_id="connors_rsi2_equity",
        decision_source="edge_registry",
    )
    assert ok_hp and reason_hp == "daily_paper_trades=10/35"

    # Daily new-entry heat hard partition + reservation isolation
    dummy = _DummyEvaluator(hybrid, repo)
    ok_hq, r_hq = await check_daily_new_entry_heat(
        dummy,
        None,
        _sizing(0.6),
        is_paper=True,
        source_strategy_id="connors_rsi2_equity",
        decision_source="edge_registry",
    )
    assert not ok_hq and "quant track heat" in r_hq
    ok_ha, _ = await check_daily_new_entry_heat(
        dummy,
        None,
        _sizing(0.4),
        is_paper=True,
        reservation_id="ai-1",
        source_strategy_id="ai_confluence",
        decision_source="llm_debate",
    )
    assert ok_ha
    ok_ha2, _ = await check_daily_new_entry_heat(
        dummy, None, _sizing(0.2), is_paper=True, source_strategy_id="ai_confluence", decision_source="llm_debate"
    )
    assert not ok_ha2
    release_daily_heat_reservation("ai-1", is_paper=True)
    # Invalid repo heat fails closed
    bad_repo = SimpleNamespace(
        get_daily_new_entry_heat_pct=AsyncMock(side_effect=lambda **_kw: None if _kw.get("track") else 1.0)
    )
    ok_bh, r_bh = await check_daily_new_entry_heat(
        _DummyEvaluator(hybrid, bad_repo),
        None,
        _sizing(0.4),
        is_paper=True,
        source_strategy_id="ai_confluence",
        decision_source="llm_debate",
    )
    assert not ok_bh and "unverifiable" in r_bh
    clear_daily_heat_reservations()


async def test_sql_repositories_anti_spoofing_and_track_partition(mem_session: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    # 50 verified Quant S1 wins + 3 spoofed AI rows (missing deal, NaN, open)
    for i in range(50):
        mem_session.add(
            PaperTradeRecord(
                symbol="AAPL",
                direction="buy",
                entry_price=100.0,
                stop_loss=95.0,
                take_profit=110.0,
                opened_at=now - timedelta(hours=1),
                status="closed",
                accounting_status="ok",
                pnl_pct=1.2 if i < 40 else -0.5,
                initial_risk_pct=0.5,
                decision_source="edge_registry",
                source_strategy_id="connors_rsi2_equity",
            )
        )
    mem_session.add_all(
        [
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                stop_loss=1.09,
                take_profit=1.12,
                opened_at=now,
                status="closed",
                accounting_status="unreconciled_missing_deal",
                pnl_pct=5.0,
                initial_risk_pct=0.9,
                decision_source="llm_debate",
                source_strategy_id="ai_confluence",
            ),
            PaperTradeRecord(
                symbol="GBPUSD",
                direction="buy",
                entry_price=1.2,
                stop_loss=1.19,
                take_profit=1.22,
                opened_at=now,
                status="closed",
                accounting_status="ok",
                pnl_pct=float("nan"),
                initial_risk_pct=0.9,
                decision_source="llm_debate",
                source_strategy_id="ai_confluence",
            ),
            PaperTradeRecord(
                symbol="USDJPY",
                direction="buy",
                entry_price=150.0,
                stop_loss=149.0,
                take_profit=152.0,
                opened_at=now,
                status="open",
                accounting_status="ok",
                pnl_pct=None,
                initial_risk_pct=0.9,
                decision_source="llm_debate",
                source_strategy_id="ai_confluence",
            ),
        ]
    )
    mem_session.add(
        Position(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            sl=1.09,
            tp=1.12,
            volume=0.1,
            opened_at=now,
            status="open",
            is_paper=False,
            decision_source="llm_debate",
            source_strategy_id="ai_confluence",
        )
    )
    mem_session.add(
        Order(
            symbol="AAPL",
            order_type="market",
            direction="buy",
            requested_price=100.0,
            stop_loss=95.0,
            take_profit=110.0,
            requested_volume=1.0,
            created_at=now,
            status=OrderStatus.SUBMITTED,
            is_paper=False,
            decision_source="edge_registry",
            source_strategy_id="connors_rsi2_equity",
        )
    )
    await mem_session.commit()

    exec_repo = SqlAlchemyExecutionOrderStoreRepository()
    op_repo = SqlAlchemyServiceOperatorStoreRepository()

    # Unknown track fails closed (matches nothing)
    assert (await exec_repo.get_paper_trade_counts(tx=mem_session, track="bogus")).closed == 0
    assert len(verified_closed_predicates(PaperTradeRecord)) == 5
    assert len(paper_scope_predicates(PaperTradeRecord, strategy_ids=("s1",), track="quant")) == 2
    assert len(paper_scope_predicates(PaperTradeRecord, strategy_ids=None, track=None)) == 0
    assert track_predicate("bogus", PaperTradeRecord.source_strategy_id, PaperTradeRecord.decision_source) is not None

    q_counts = await exec_repo.get_paper_trade_counts(tx=mem_session, track="quant")
    a_counts = await exec_repo.get_paper_trade_counts(tx=mem_session, track="ai")
    assert (q_counts.closed, q_counts.wins) == (50, 40)
    assert (a_counts.closed, a_counts.wins) == (0, 0)

    q_rows = await op_repo.list_closed_paper_trade_pnl(tx=mem_session, track="quant")
    a_rows = await op_repo.list_closed_paper_trade_pnl(tx=mem_session, track="ai")
    assert len(q_rows) == 50
    assert len(a_rows) == 0

    # Daily heat query skips other track cleanly
    heat_repo = SimpleNamespace(
        settings=_hf9_settings("hybrid"),
        _query_account_equity_and_balance=AsyncMock(return_value=(10000.0, 10000.0)),
    )
    ai_heat = await query_daily_new_entry_heat_pct(
        heat_repo, mem_session, is_paper=True, today_start=now - timedelta(days=1), track="ai"
    )
    assert ai_heat == pytest.approx(2.7)  # 3 AI paper rows * 0.9%
    live_q_heat = await query_daily_new_entry_heat_pct(
        heat_repo, mem_session, is_paper=False, today_start=now - timedelta(days=1), track="quant"
    )
    assert live_q_heat is not None and live_q_heat > 0.0

    # ConfigManagementService: 50 S1 wins MUST NOT graduate hybrid (AI has 0, E8 has 0)
    with patch("monika.application.services.config_management_service.resolve_port", return_value=op_repo):
        grad_hybrid = await ConfigManagementService.check_paper_graduation(mem_session, _hf9_settings("hybrid"))
        assert grad_hybrid.passed is False and "ai:" in grad_hybrid.reason

        # Even if AI passes, untested quant sleeve (e.g. E8) blocks hybrid graduation
        for _ in range(50):
            mem_session.add(
                PaperTradeRecord(
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.1,
                    stop_loss=1.09,
                    take_profit=1.12,
                    opened_at=now,
                    status="closed",
                    accounting_status="ok",
                    pnl_pct=1.0,
                    decision_source="llm_debate",
                    source_strategy_id="ai_confluence",
                )
            )
        await mem_session.commit()
        grad_sleeve = await ConfigManagementService.check_paper_graduation(mem_session, _hf9_settings("hybrid"))
        assert grad_sleeve.passed is False and "Sleeve" in grad_sleeve.reason


async def test_preflight_blocks_ai_and_untested_sleeve_piggyback() -> None:
    settings = _hf9_settings("hybrid")
    exec_self = SimpleNamespace(
        dry_run=False, settings=settings, risk_gate=SimpleNamespace(max_positions=28), broker_adapter=None
    )
    order_store = MagicMock()
    order_store.has_position_for_analysis = AsyncMock(return_value=False)
    order_store.find_high_impact_events = AsyncMock(return_value=[])
    broker_gw = MagicMock(is_live_terminal_broker=MagicMock(return_value=False))

    # AI analysis gets 0 verified AI trades despite 50 quant wins
    order_store.get_paper_trade_counts = AsyncMock(
        side_effect=lambda **kw: (
            SimpleNamespace(total=0, closed=0, wins=0)
            if kw.get("track") == "ai"
            else SimpleNamespace(total=50, closed=50, wins=40)
        )
    )
    ai_ana = SimpleNamespace(
        id=1, source_strategy_id="ai_confluence", decision_source="llm_debate", generated_at=None, brief_id=None
    )
    with (
        patch("monika.application.agent.estop.is_estop_active", return_value=False),
        patch("monika.application.execution.service.order_executor.is_analysis_executed", return_value=False),
    ):
        res_ai = await run_preflight_eligibility_checks(
            exec_self,
            session=None,
            analysis=ai_ana,
            start=datetime.now(timezone.utc),
            symbol="EURUSD",
            decision="buy",
            is_post_release=False,
            get_session=None,
            order_store=order_store,
            broker_gateway=broker_gw,
        )
        assert res_ai is not None and "insufficient_paper_trades" in res_ai.risk_checks_failed

        # Untested E8 cannot piggyback on 50 S1 wins
        order_store.get_paper_trade_counts = AsyncMock(
            side_effect=lambda **kw: (
                SimpleNamespace(total=0, closed=0, wins=0)
                if kw.get("strategy_ids") == ("equity_gap_fade_bear_short",)
                else SimpleNamespace(total=50, closed=50, wins=40)
            )
        )
        e8_ana = SimpleNamespace(
            id=2,
            source_strategy_id="equity_gap_fade_bear_short",
            decision_source="edge_registry",
            generated_at=None,
            brief_id=None,
        )
        res_e8 = await run_preflight_eligibility_checks(
            exec_self,
            session=None,
            analysis=e8_ana,
            start=datetime.now(timezone.utc),
            symbol="SPY",
            decision="sell",
            is_post_release=False,
            get_session=None,
            order_store=order_store,
            broker_gateway=broker_gw,
        )
        assert res_e8 is not None and "insufficient_sleeve_paper_trades" in res_e8.risk_checks_failed


async def test_cycle_scheduler_scopes_blocked_key_per_track(monkeypatch: pytest.MonkeyPatch) -> None:
    configs: dict[str, SimpleNamespace] = {}

    class _FakeCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_a):
            return False

    fake_store = SimpleNamespace(
        open_tx=lambda **_k: _FakeCtx(),
        is_budget_paused=AsyncMock(return_value=False),
        get_rolling_7day_cost=AsyncMock(return_value=0.0),
        get_system_config_row=AsyncMock(side_effect=lambda key, tx=None: configs.get(key)),
        upsert_system_config=AsyncMock(
            side_effect=lambda key, value, tx=None: configs.__setitem__(key, SimpleNamespace(key=key, value=value))
        ),
        commit_tx=AsyncMock(),
        create_cache_warmer=lambda _settings: None,
    )
    fake_orders = SimpleNamespace(
        get_paper_trade_counts=AsyncMock(
            side_effect=lambda tx=None, track=None: (
                SimpleNamespace(total=60, closed=60, wins=10)
                if track == "quant"
                else SimpleNamespace(total=60, closed=60, wins=45)
            )
        )
    )
    monkeypatch.setattr(
        cs_mod, "resolve_port", lambda name, _proto: fake_orders if name == "execution_order_store" else fake_store
    )
    import monika.application.validation.data_validator as dv_mod
    import monika.application.analytics.edge_tracker as edge_mod

    monkeypatch.setattr(
        dv_mod, "validate_data_freshness", lambda *_a, **_k: AsyncMock(return_value={"ready": True, "errors": []})()
    )
    monkeypatch.setattr(
        edge_mod,
        "compute_edge_status",
        lambda _s: AsyncMock(return_value={"status": "positive_edge", "total_trades": 60})(),
    )
    sched = CycleScheduler(settings=_hf9_settings("hybrid"), dry_run=False)
    res = await sched._pre_cycle_setup(forced=False)
    assert configs["auto_execute_paper_blocked:quant"].value == "true"
    assert "auto_execute_paper_blocked:ai" not in configs
    assert res["track_auto_execute"] == {"quant": False, "ai": True}
    assert res["effective_auto_execute"] is True
