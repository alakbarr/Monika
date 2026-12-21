"""Commit 3 tests: Linear Decimal CPPI, unified paper equity, daily heat cap, MTM weekly DD & strategy TimesFM sizing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from hypothesis import given, settings as hyp_settings, strategies as st
import pytest

import monika.core.primitives.clock as clock
from monika.application.analytics.paper_fill_evaluator import apply_swap_cost_to_pnl_pct
from monika.application.scheduler.cppi_nav_sync import refresh_cppi_nav_state
from monika.core.config._schemas_cppi import CppiGovernorConfig
from monika.core.config._schemas_timesfm import TimesFMMeanReversionGateConfig, TimesFMSizingConfig
from monika.core.config._schemas_trading import RiskConfig
from monika.core.container import ServiceContainer
from monika.core.risk.paper_equity import compute_compounded_paper_equity
from monika.domain.entities.order import OrderStatus
from monika.domain.ports.daily_heat_port import DailyNewEntryHeatPort
from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort
from monika.domain.risk._cppi_sizing_hook import apply_readonly_cppi_sizing
from monika.domain.risk._timesfm_sizing import apply_timesfm_sizing_multiplier
from monika.domain.risk.cppi_governor import (
    DEAL_TYPE_BALANCE,
    MAX_SANE_EQUITY,
    advance_nav_state,
    compute_live_balance_flow_from_deals,
    cppi_nav_state_key,
    evaluate_linear_cppi_multiplier,
    parse_cppi_nav_state,
)
from monika.domain.risk.position_sizing import PositionSizer, SizingResult
from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.risk_state_manager import apply_parameter_update
from monika.domain.risk.timesfm_math import evaluate_causal_wf_decision, evaluate_strategy_timesfm_sizing
from monika.infrastructure.database.models import (
    Order,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TradeOutcome,
)
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository


def test_unified_compounded_paper_equity_and_schemas() -> None:
    """Compounded paper equity matches exact Decimal product, skips None/non-finite, and floors at 0."""
    eq = compute_compounded_paper_equity(Decimal("10000"), [10.0, None, -10.0, float("nan"), Decimal("5.0")])
    # 10000 * 1.10 * 0.90 * 1.05 = 10395.00
    assert eq == Decimal("10395.0000")
    assert compute_compounded_paper_equity(Decimal("10000"), [-120.0]) == Decimal("0")
    assert compute_compounded_paper_equity(Decimal("-5"), [10.0]) == Decimal("0")
    assert compute_compounded_paper_equity(float("nan"), [10.0]) == Decimal("0")

    # Pydantic schema validation & bounds
    cfg = CppiGovernorConfig()
    assert cfg.enabled is True and cfg.max_boost_multiplier == 1.40 and cfg["dd_floor_pct"] == 14.0
    assert "enabled" in cfg and cfg.get("friday_max_multiplier") == 1.00
    with pytest.raises(ValueError, match="friday_max_multiplier"):
        CppiGovernorConfig(min_multiplier=0.8, friday_max_multiplier=0.5)

    rc = RiskConfig(max_daily_new_entry_heat_pct=6.5, cppi_governor=cfg)
    assert rc.max_daily_new_entry_heat_pct == 6.5 and rc.cppi_governor is not None

    mr = TimesFMMeanReversionGateConfig()
    assert mr.per_strategy_drop_quantile == {"connors_rsi2_equity": 0.0, "equity_intraday_gap_fade": 0.22}
    with pytest.raises(ValueError, match="per_strategy_drop_quantile"):
        TimesFMMeanReversionGateConfig(per_strategy_drop_quantile={"connors_rsi2_equity": 0.9})
    sz = TimesFMSizingConfig()
    assert sz.max_multiplier == 1.25


def test_cppi_linear_formula_friday_cap_balance_deal_invariance_and_throughput() -> None:
    """Linear Decimal CPPI matches exact math, caps Friday all-day, is deposit-invariant, and runs fast."""
    wed = datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc)
    fri_early = datetime(2026, 6, 12, 0, 5, tzinfo=timezone.utc)
    sat = datetime(2026, 6, 13, 14, 0, tzinfo=timezone.utc)

    # 0% DD on Wednesday -> 1.40x boost
    d0 = evaluate_linear_cppi_multiplier(current_equity=10000, hwm_equity=10000, utc_now=wed)
    assert d0.multiplier == Decimal("1.4000") and d0.friday_capped is False

    # 7% DD (half of 14% floor) -> 1.40 * (1 - 0.5) = 0.70x
    d_half = evaluate_linear_cppi_multiplier(current_equity=9300, hwm_equity=10000, utc_now=wed)
    assert d_half.multiplier == Decimal("0.7000")

    # 14%+ DD -> clamped at min 0.30x
    d_floor = evaluate_linear_cppi_multiplier(current_equity=8000, hwm_equity=10000, utc_now=wed)
    assert d_floor.multiplier == Decimal("0.3000")

    # All-day Friday & weekend cap <= 1.00x (even at 00:05 UTC!)
    d_fri = evaluate_linear_cppi_multiplier(current_equity=10000, hwm_equity=10000, utc_now=fri_early)
    d_sat = evaluate_linear_cppi_multiplier(current_equity=10000, hwm_equity=10000, utc_now=sat)
    assert d_fri.multiplier == Decimal("1.0000") and d_fri.friday_capped is True
    assert d_sat.multiplier == Decimal("1.0000") and d_sat.friday_capped is True

    # Extreme equity > MAX_SANE_EQUITY (1e22) -> fail-closed 0.50x
    d_huge = evaluate_linear_cppi_multiplier(current_equity=1e22, hwm_equity=10000, utc_now=wed)
    assert d_huge.multiplier == Decimal("0.5000") and "fail_closed" in d_huge.reason
    assert MAX_SANE_EQUITY == Decimal("1000000000000")

    # Deposit/withdrawal invariance via verified MT5 DEAL_TYPE_BALANCE (type=2) deals
    st0 = advance_nav_state(None, current_equity=10000, updated_at=wed)
    assert st0 is not None and Decimal(st0["hwm_nav"]) == Decimal("10000.000000")
    # 5% trading loss -> equity 9500, nav 9500, hwm stays 10000
    st1 = advance_nav_state(st0, current_equity=9500, updated_at=wed)
    assert st1 is not None and Decimal(st1["last_nav"]) == Decimal("9500.000000")
    # Deposit +$10,000 (DEAL_TYPE_BALANCE=2) -> equity 19500, units increase so NAV stays 9500 & DD stays 5%!
    deals = [
        {"type": DEAL_TYPE_BALANCE, "ticket": 100, "profit": 500.0},  # <= watermark ignored
        {"type": 0, "ticket": 200, "profit": 9999.0},  # non-balance trade ignored
        {"type": DEAL_TYPE_BALANCE, "ticket": 201, "profit": 10000.0},
    ]
    net_flow, new_tk = compute_live_balance_flow_from_deals(deals, last_balance_deal_ticket=100)
    assert net_flow == Decimal("10000.0") and new_tk == 201
    st2 = advance_nav_state(st1, current_equity=19500, net_balance_flow_usd=net_flow, last_balance_deal_ticket=new_tk)
    assert st2 is not None
    assert abs(Decimal(st2["last_nav"]) - Decimal("9500")) < Decimal("0.01")
    assert Decimal(st2["hwm_nav"]) == Decimal("10000.000000")
    assert parse_cppi_nav_state(json.dumps(st2)) is not None
    assert parse_cppi_nav_state("{bad") is None

    # Throughput check (<15s per 100k evals -> verify 20k runs well under 3s)
    t0 = time.perf_counter()
    for _ in range(10000):
        evaluate_linear_cppi_multiplier(current_equity=9600, hwm_equity=10000, utc_now=wed)
    elapsed_10k = time.perf_counter() - t0
    assert elapsed_10k < 1.5  # extrapolates cleanly well under 15s / 100k


@hyp_settings(max_examples=120, deadline=None)
@given(
    eq=st.floats(allow_nan=True, allow_infinity=True),
    hwm=st.floats(allow_nan=True, allow_infinity=True),
)
def test_hypothesis_cppi_always_bounded_finite_fail_closed(eq: float, hwm: float) -> None:
    """Property test: arbitrary floats (NaN/Inf/neg/1e22) never crash and always stay in [0.30, 1.40]."""
    dec = evaluate_linear_cppi_multiplier(
        current_equity=eq,
        hwm_equity=hwm,
        utc_now=datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc),
    )
    assert dec.multiplier.is_finite()
    assert Decimal("0.30") <= dec.multiplier <= Decimal("1.40")


@pytest.mark.asyncio
async def test_readonly_cppi_hook_single_eval_double_core_and_out_of_tx_sync(db_session: Any) -> None:
    """CPPI hook performs ZERO DB writes during sizing, runs ONCE across double _calculate_core(), & syncs out-of-tx."""
    wed = datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc)
    # Seed 2 closed paper trades: +10% and +10% -> compounded 10000 * 1.1 * 1.1 = 12100 (NOT linear 12000!)
    db_session.add_all(
        [
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                stop_loss=1.09,
                take_profit=1.12,
                status="closed",
                pnl_pct=10.0,
                initial_risk_pct=1.0,
                opened_at=wed - timedelta(days=3),
                closed_at=wed - timedelta(days=2),
            ),
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1,
                stop_loss=1.09,
                take_profit=1.12,
                status="closed",
                pnl_pct=10.0,
                initial_risk_pct=1.0,
                opened_at=wed - timedelta(days=2),
                closed_at=wed - timedelta(days=1),
            ),
        ]
    )
    await db_session.commit()

    settings: dict[str, Any] = {
        "trading": {
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "risk": {
                "risk_percent_per_trade": 1.0,
                "max_lot_per_symbol": 50.0,
                "min_risk_multiplier_floor": 0.50,
                "cppi_governor": {
                    "enabled": True,
                    "dd_floor_pct": 14.0,
                    "min_multiplier": 0.30,
                    "max_boost_multiplier": 1.40,
                    "friday_cap_all_day": True,
                    "friday_max_multiplier": 1.00,
                    "stale_mtm_fallback_multiplier": 0.50,
                },
            },
            "timesfm": {"sizing": {"enabled": False, "hard_single_trade_cap_pct": 3.50}},
        }
    }
    repo = SqlAlchemyRiskRepository(db_session, settings=settings)
    eq, bal = await repo.get_account_equity_and_balance(is_paper=True, session=db_session)
    assert eq == pytest.approx(12100.0, rel=1e-6) and bal == pytest.approx(12100.0, rel=1e-6)

    # Seed persisted HWM=15000 so current equity 12100 is at 19.33% DD -> CPPI=0.30x (BELOW min_risk_multiplier_floor=0.50!)
    state_key = cppi_nav_state_key(True)
    await SystemConfig.upsert(
        db_session,
        key=state_key,
        value=json.dumps({"units": "1", "hwm_nav": "15000", "last_nav": "15000", "last_equity": "15000"}),
        description="test cppi state",
    )
    await db_session.commit()

    # Fake MT5 with calc_margin so PositionSizer.calculate_with_session invokes _calculate_core TWICE
    fake_mt5 = MagicMock()
    fake_mt5.calc_margin = AsyncMock(return_value={"required_margin_usd": 50.0})
    sizer = PositionSizer(settings, mt5_client=fake_mt5)
    with (
        patch.object(clock, "now", return_value=wed),
        patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo),
    ):
        res = await sizer.calculate_with_session(
            db_session,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1150,
            account_equity=12100.0,
            is_paper=True,
            deterministic_quant=True,
        )
    assert res.is_valid is True
    # Applied ONCE (0.30%, NOT 0.09%!) and NOT clamped up by min_risk_multiplier_floor=0.50!
    assert res.risk_percent == pytest.approx(0.30, abs=1e-3)
    assert res.metadata["cppi"]["multiplier"] == pytest.approx(0.30, abs=1e-3)
    assert res.metadata["cppi"]["state_source"] == "persisted_nav_state"
    # Verify ZERO mutation of persisted state during sizing!
    raw_after = await repo.get_system_config_value(state_key, session=db_session)
    assert json.loads(raw_after)["hwm_nav"] == "15000"

    # Dedicated out-of-tx sync updates state cleanly
    class _TxCtx:
        async def __aenter__(self) -> Any:
            return db_session

        async def __aexit__(self, *_exc: object) -> None:
            return None

    async def _upsert_cfg(*, key: str, value: str, tx: Any) -> None:
        await SystemConfig.upsert(tx, key=key, value=value, description="sync")

    async def _commit_tx(*, tx: Any) -> None:
        await tx.commit()

    fake_store = MagicMock(spec=SchedulerCycleStorePort)
    fake_store.open_tx = lambda read_only=False: _TxCtx()
    fake_store.upsert_system_config = AsyncMock(side_effect=_upsert_cfg)
    fake_store.commit_tx = AsyncMock(side_effect=_commit_tx)
    container = ServiceContainer.get_instance()
    prev_store = container.get("scheduler_cycle_store") if container.has("scheduler_cycle_store") else None
    container.register_instance("scheduler_cycle_store", fake_store)
    try:
        with patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo):
            synced = await refresh_cppi_nav_state(is_paper=True, now_utc=wed)
    finally:
        if prev_store is not None:
            container.register_instance("scheduler_cycle_store", prev_store)
    assert synced is not None and Decimal(synced["last_nav"]) == Decimal("12100.000000")
    assert Decimal(synced["hwm_nav"]) == Decimal("15000.000000")

    # apply_swap_cost_to_pnl_pct uses running_equity when provided
    fake_trade: Any = SimpleNamespace(symbol="EURUSD", direction="buy", entry_price=1.1, requested_lot=1.0)
    with patch("monika.domain.market.swap_estimator.estimate_swap_cost", AsyncMock(return_value=-10.0)):
        adj = await apply_swap_cost_to_pnl_pct(
            settings=settings,
            trade=fake_trade,
            pnl_pct=1.0,
            holding_hours=48.0,
            start_time=wed,
            mt5_client=None,
            running_equity=20000.0,
        )
    assert adj == pytest.approx(1.0 - (10.0 / 20000.0) * 100.0, rel=1e-6)


@pytest.mark.asyncio
async def test_daily_new_entry_heat_dedup_legacy_null_hot_reload_and_weekly_mtm_dd(db_session: Any) -> None:
    """Daily heat deduplicates Order->Position->Paper/Outcome, handles legacy NULL, rejects >6.5%, & weekly MTM works."""
    now = datetime(2026, 6, 10, 15, 0, tzinfo=timezone.utc)
    today_open = now - timedelta(hours=2)
    settings: dict[str, Any] = {
        "trading": {
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "risk": {
                "risk_percent_per_trade": 1.0,
                "max_daily_new_entry_heat_pct": 6.5,
                "max_weekly_drawdown_percent": 10.0,
                "max_daily_drawdown_percent": 4.0,
            },
        }
    }
    repo = SqlAlchemyRiskRepository(db_session, settings=settings)
    assert isinstance(repo, DailyNewEntryHeatPort)

    # 1. Paper mode dedup: PaperTradeRecord (analysis_id=501, 2.5%) + linked Position (analysis_id=501) + linked Order (analysis_id=501) -> counted ONCE!
    # Plus legacy NULL risk paper trade -> falls back to 1.0% with warning! Plus standalone open paper 2.0% -> total 5.5%
    ord1 = Order(
        id="ord-c3-1",
        client_order_id="CL-C3-1",
        analysis_id=501,
        symbol="EURUSD",
        order_type="MARKET",
        direction="BUY",
        requested_price=1.10,
        requested_volume=0.5,
        stop_loss=1.09,
        status=OrderStatus.PARTIALLY_FILLED,
        is_paper=True,
        created_at=today_open,
    )
    pos1 = Position(
        order_id="ord-c3-1",
        analysis_id=501,
        symbol="EURUSD",
        direction="buy",
        volume=0.5,
        entry_price=1.10,
        sl=1.09,
        opened_at=today_open,
        status="open",
        is_paper=True,
    )
    p1 = PaperTradeRecord(
        analysis_id=501,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        stop_loss=1.09,
        initial_stop_loss=1.09,
        take_profit=1.13,
        initial_risk_pct=2.5,
        risk_pct=2.5,
        opened_at=today_open,
        status="open",
        is_pending_fill=False,
    )
    p_legacy = PaperTradeRecord(
        symbol="GBPUSD",
        direction="buy",
        entry_price=1.25,
        stop_loss=1.24,
        initial_stop_loss=1.24,
        take_profit=1.28,
        initial_risk_pct=None,
        risk_pct=None,
        opened_at=today_open,
        status="closed",
        pnl_pct=-0.5,
        closed_at=now - timedelta(minutes=30),
        is_pending_fill=False,
    )
    p_extra = PaperTradeRecord(
        symbol="XAUUSD",
        direction="buy",
        entry_price=2300.0,
        stop_loss=2280.0,
        initial_stop_loss=2280.0,
        take_profit=2360.0,
        initial_risk_pct=2.0,
        risk_pct=2.0,
        opened_at=today_open,
        status="open",
        is_pending_fill=False,
    )
    db_session.add_all([ord1, pos1, p1, p_legacy, p_extra])
    await db_session.flush()
    # Explicitly force SQL NULL on legacy row (bypassing SQLAlchemy column default=0.75)
    from sqlalchemy import update as _sa_update

    await db_session.execute(
        _sa_update(PaperTradeRecord)
        .where(PaperTradeRecord.id == p_legacy.id)
        .values(risk_pct=None, initial_risk_pct=None)
    )
    # Seed latest prices for MTM weekly drawdown: EURUSD crashed -12% unrealized!
    db_session.add_all(
        [
            PriceOHLCV(
                symbol="EURUSD",
                timeframe="M15",
                timestamp=now - timedelta(minutes=5),
                open=1.06,
                high=1.06,
                low=1.06,
                close=1.06,  # -4R * 2.5% = -10.0% unrealized!
                volume=10.0,
            ),
            PriceOHLCV(
                symbol="XAUUSD",
                timeframe="M15",
                timestamp=now - timedelta(minutes=5),
                open=2300.0,
                high=2300.0,
                low=2300.0,
                close=2300.0,
                volume=10.0,
            ),
        ]
    )
    await db_session.commit()

    gate = RiskGate(settings, data_provider=repo)
    sizing_ok = SizingResult(
        symbol="USDJPY",
        direction="buy",
        entry_price=150.0,
        stop_loss=149.0,
        take_profit=152.0,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=1.0,
        sl_distance_pips=100.0,
        pip_value_per_lot=10.0,
        raw_lots=0.1,
        recommended_lots=0.1,
        rr_ratio=2.0,
        is_valid=True,
    )
    sizing_over = SizingResult(
        symbol="USDJPY",
        direction="buy",
        entry_price=150.0,
        stop_loss=149.0,
        take_profit=152.0,
        account_equity=10000.0,
        risk_percent=1.5,
        risk_amount_usd=150.0,
        sl_distance_price=1.0,
        sl_distance_pips=100.0,
        pip_value_per_lot=10.0,
        raw_lots=0.15,
        recommended_lots=0.15,
        rr_ratio=2.0,
        is_valid=True,
    )

    with patch.object(clock, "now", return_value=now):
        # 5.5% used + 1.0% proposed = 6.5% <= 6.5% -> PASS
        ok1, msg1 = await gate.portfolio_checks.check_daily_new_entry_heat(db_session, sizing_ok, is_paper=True)
        assert ok1 is True and "6.50%/6.50%" in msg1
        # 5.5% used + 1.5% proposed = 7.0% > 6.5% -> STRICT HARD REJECT!
        ok2, msg2 = await gate.portfolio_checks.check_daily_new_entry_heat(db_session, sizing_over, is_paper=True)
        assert ok2 is False and "7.00%" in msg2

        # Hot-reload raising cap to 8.0% allows 7.0% immediately
        apply_parameter_update(
            gate, {"max_daily_new_entry_heat_pct": 8.0, "cppi_governor": {"max_boost_multiplier": 1.25}}
        )
        assert gate.max_daily_new_entry_heat_pct == 8.0
        ok3, _ = await gate.portfolio_checks.check_daily_new_entry_heat(db_session, sizing_over, is_paper=True)
        assert ok3 is True

        # Weekly MTM drawdown catches -0.5% realized + -10.0% open unrealized = -10.5% <= -10.0% limit!
        w_ok, w_msg = await gate.portfolio_checks.check_weekly_drawdown(db_session, equity=10000.0, is_paper=True)
        assert w_ok is False and "Weekly loss" in w_msg

    # Live mode dedup: Order -> Position -> TradeOutcome all correlated -> counted ONCE
    ord_live = Order(
        id="ord-live-1",
        client_order_id="CL-LIVE-1",
        analysis_id=601,
        symbol="EURUSD",
        order_type="MARKET",
        direction="BUY",
        requested_price=1.10,
        requested_volume=0.1,
        stop_loss=1.09,
        status=OrderStatus.ACCEPTED,
        is_paper=False,
        created_at=today_open,
    )
    pos_live = Position(
        order_id="ord-live-1",
        analysis_id=601,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=1.10,
        sl=1.09,
        opened_at=today_open,
        status="closed",
        is_paper=False,
    )
    db_session.add_all([ord_live, pos_live])
    await db_session.flush()
    out_live = TradeOutcome(
        position_id=pos_live.id,
        analysis_id=601,
        symbol="EURUSD",
        direction="buy",
        opened_at=today_open,
        closed_at=now,
        pnl_usd=-100.0,
    )
    db_session.add(out_live)
    await db_session.commit()
    live_heat = await repo.get_daily_new_entry_heat_pct(
        is_paper=False, today_start=now.replace(hour=0, minute=0), session=db_session
    )
    assert live_heat == pytest.approx(1.0, abs=1e-4)  # single fallback entry, NOT 3x!


@pytest.mark.asyncio
async def test_timesfm_zero_veto_propagation_and_all_6_strategy_rules(db_session: Any) -> None:
    """_timesfm_sizing propagates 0.0 veto fail-closed to PositionSizer & applies exact 6-strategy rules."""
    settings: dict[str, Any] = {
        "trading": {
            "risk": {"risk_percent_per_trade": 1.0, "dynamic_risk_scaling": False},
            "timesfm": {"sizing": {"enabled": True, "allow_bounded_boost": True, "hard_single_trade_cap_pct": 3.5}},
        }
    }

    # 1. Explicit risk_multiplier=0.0 veto propagates to 0.0 (and PositionSizer rejects!)
    rp_v, _ = await apply_timesfm_sizing_multiplier(
        db_session,
        "#AAPL",
        "buy",
        100.0,
        1.5,
        1.5,
        settings["trading"]["risk"],
        settings,
        None,
        True,
        source_strategy_id="connors_rsi2_equity",
        timesfm_meta={"risk_multiplier": 0.0},
        deterministic_quant=True,
    )
    assert rp_v == 0.0

    sizer = PositionSizer(settings)
    sz_vetoed = await sizer.calculate_with_session(
        db_session,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1150,
        account_equity=10000.0,
        is_paper=True,
        is_backtest=True,
        deterministic_quant=True,
        source_strategy_id="connors_rsi2_equity",
        timesfm_meta={"risk_multiplier": 0.0},
    )
    assert sz_vetoed.is_valid is False and sz_vetoed.recommended_lots == 0.0

    # 2. S1 crash-only per_strategy_drop_quantile=0.0
    ok_s1, m_s1, r_s1 = evaluate_causal_wf_decision(
        strategy_id="connors_rsi2_equity",
        frame_metrics={"dt_ens3": 0.8, "d1_ens3": -0.06, "vr_ens2": 1.0, "clean_sota_score": -0.5},
        prior_scores=[],
        gate_cfg={"per_strategy_drop_quantile": {"connors_rsi2_equity": 0.0}},
    )
    assert ok_s1 is True and m_s1 == 1.25 and r_s1 == "s1_crash_only_tiered"

    # 3. S2 removed from defensive_only_strategies -> exact tiered rule
    assert evaluate_causal_wf_decision(
        strategy_id="index_ibs_pullback",
        frame_metrics={"dt_ens3": 1.9, "vr_ens2": 1.0, "clean_sota_score": 0.0},
        prior_scores=[],
        sizing_cfg={"defensive_only_strategies": []},
    )[:2] == (True, 0.50)
    assert evaluate_causal_wf_decision(
        strategy_id="index_ibs_pullback",
        frame_metrics={"dt_ens3": 0.8, "vr_ens2": 1.0, "clean_sota_score": -0.1},
        prior_scores=[],
        sizing_cfg={"defensive_only_strategies": []},
    )[:2] == (True, 1.20)
    assert evaluate_causal_wf_decision(
        strategy_id="index_ibs_pullback",
        frame_metrics={"dt_ens3": 0.8, "vr_ens2": 0.8, "clean_sota_score": -0.9},
        prior_scores=[],
        sizing_cfg={"defensive_only_strategies": []},
    )[:2] == (True, 0.80)

    # 4. S3 metals_donchian_trend: <0.85 soft tilt, 1.05..2.40 linear ramp (max 1.15), >=2.40 -> 0.50, miscov -> 0.85
    m_chop = evaluate_strategy_timesfm_sizing(
        strategy_id="metals_donchian_trend", sota_meta={"horizon_matched_vol_ratio": 0.80}
    )
    m_exp = evaluate_strategy_timesfm_sizing(
        strategy_id="metals_donchian_trend", sota_meta={"horizon_matched_vol_ratio": 1.30}
    )
    m_misc = evaluate_strategy_timesfm_sizing(
        strategy_id="metals_donchian_trend",
        sota_meta={"horizon_matched_vol_ratio": 1.30, "miscoverage_riskoff": True},
    )
    assert m_chop is not None and 0.80 <= m_chop[0] < 1.0
    assert m_exp is not None and m_exp[0] == pytest.approx(1.0278, abs=1e-4)
    assert m_misc is not None and m_misc[0] == 0.85

    # 5. london_gold_breakout: strictly neutral 1.00x
    assert evaluate_strategy_timesfm_sizing(
        strategy_id="london_gold_breakout", sota_meta={"horizon_matched_vol_ratio": 0.50}
    ) == (1.0, "london_gold_neutral")

    # 6. crypto_donchian_h4: parabolic drift > 0.60 -> 0.50, <= 0.0 -> 1.15
    c_para = evaluate_strategy_timesfm_sizing(strategy_id="crypto_donchian_h4", sota_meta={"raw_drift_atr": 0.85})
    c_fresh = evaluate_strategy_timesfm_sizing(strategy_id="crypto_donchian_h4", sota_meta={"raw_drift_atr": -0.10})
    assert c_para is not None and c_para[0] == 0.50
    assert c_fresh is not None and c_fresh[0] == 1.15

    # 7. End-to-end metals_donchian_trend chop veto through apply_timesfm_sizing_multiplier reading sota_meta
    fake_prov = MagicMock()
    fake_prov.get_latest_timesfm_forecast = AsyncMock(
        return_value={
            "is_fallback": False,
            "volatility_expansion_ratio": 1.0,
            "sota_meta": {"horizon_matched_vol_ratio": 0.72},
        }
    )
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=fake_prov):
        rp_m, _ = await apply_timesfm_sizing_multiplier(
            db_session,
            "XAUUSD",
            "buy",
            2300.0,
            1.5,
            1.5,
            settings["trading"]["risk"],
            settings,
            None,
            True,
            source_strategy_id="metals_donchian_trend",
            deterministic_quant=True,
        )
    assert rp_m == pytest.approx(1.5 * round(0.80 + 0.20 * (0.72 / 0.85), 4), abs=1e-4)

    # Backtest override on apply_readonly_cppi_sizing
    rp_bt, _, meta_bt = await apply_readonly_cppi_sizing(
        session=db_session,
        symbol="EURUSD",
        account_equity=10000.0,
        risk_pct=1.0,
        risk_ceiling=1.0,
        risk_cfg={},
        settings_dict=settings,
        is_paper=True,
        is_backtest_run=True,
        cppi_multiplier_override=1.25,
    )
    assert rp_bt == pytest.approx(1.25) and meta_bt is not None and meta_bt["reason"] == "backtest_override"


@pytest.mark.asyncio
async def test_commit3_full_branch_coverage_all_new_modules(db_session: Any) -> None:
    """Exercise all defensive/fail-closed branches across Commit 3 new modules."""
    from monika.domain.risk._risk_gate_heat_wiring import check_behavioral_quarantine
    from monika.domain.risk.evaluators._drawdown_mtm_helpers import (
        compute_live_unrealized_mtm_pnl,
    )
    from monika.infrastructure.database.models import EquityDrawdownSnapshot

    now = datetime(2026, 6, 10, 15, 0, tzinfo=timezone.utc)

    # 1. paper_equity.py branches
    bad_init: Any = "bad"
    bad_items: Any = [True, "bad", Decimal("inf"), Decimal("10")]
    assert compute_compounded_paper_equity(bad_init, [1.0]) == Decimal("0")
    assert compute_compounded_paper_equity(Decimal("1000"), bad_items) == Decimal("1100.0")

    # 2. _schemas_cppi.py branches
    with pytest.raises(ValueError, match="finite"):
        CppiGovernorConfig.model_construct(
            enabled=True,
            dd_floor_pct=float("nan"),
            min_multiplier=0.3,
            max_boost_multiplier=1.4,
            friday_cap_all_day=True,
            friday_max_multiplier=1.0,
            stale_mtm_fallback_multiplier=0.5,
        )._validate_bounds()
    with pytest.raises(ValueError, match="min_multiplier"):
        CppiGovernorConfig.model_construct(
            enabled=True,
            dd_floor_pct=14.0,
            min_multiplier=1.5,
            max_boost_multiplier=1.2,
            friday_cap_all_day=True,
            friday_max_multiplier=1.0,
            stale_mtm_fallback_multiplier=0.5,
        )._validate_bounds()

    # 3. cppi_governor.py branches
    assert evaluate_linear_cppi_multiplier(current_equity=1000, hwm_equity=1000, dd_floor_pct=0).reason == (
        "invalid_config_fail_closed"
    )
    assert evaluate_linear_cppi_multiplier(current_equity=1000, hwm_equity=1000, nav_units=0).reason == (
        "invalid_equity_fail_closed"
    )
    assert evaluate_linear_cppi_multiplier(current_equity=1000, hwm_equity=1000, utc_now=None).multiplier == Decimal(
        "1.4000"
    )
    assert compute_live_balance_flow_from_deals([], 0) == (Decimal("0"), 0)
    obj_deals = [
        SimpleNamespace(type=DEAL_TYPE_BALANCE, ticket="bad", profit=10.0),
        SimpleNamespace(type=DEAL_TYPE_BALANCE, ticket=5, profit="bad"),
        SimpleNamespace(type=DEAL_TYPE_BALANCE, ticket=6, profit=250.0),
    ]
    assert compute_live_balance_flow_from_deals(obj_deals, 1) == (Decimal("250.0"), 6)
    assert parse_cppi_nav_state(None) is None
    assert parse_cppi_nav_state("[1,2]") is None
    assert parse_cppi_nav_state({"units": 0, "hwm_nav": 100}) is None
    assert advance_nav_state(None, current_equity=-1) is None

    # 4. _cppi_sizing_hook.py branches
    cfg_model = CppiGovernorConfig(enabled=True)
    # Backtest without override clamps to ceiling
    r_bt_no, _, m_bt_no = await apply_readonly_cppi_sizing(
        session=db_session,
        symbol="EURUSD",
        account_equity=10000.0,
        risk_pct=2.0,
        risk_ceiling=1.5,
        risk_cfg={"cppi_governor": cfg_model, "hard_single_trade_cap_pct": "bad"},
        settings_dict={},
        is_paper=True,
        is_backtest_run=True,
    )
    assert r_bt_no == 1.5 and m_bt_no is None
    # Invalid backtest override fails closed
    r_bt_bad, _, m_bt_bad = await apply_readonly_cppi_sizing(
        session=db_session,
        symbol="EURUSD",
        account_equity=10000.0,
        risk_pct=1.0,
        risk_ceiling=1.0,
        risk_cfg={},
        settings_dict={},
        is_paper=True,
        is_backtest_run=True,
        cppi_multiplier_override=-1.0,
    )
    assert r_bt_bad == 0.0 and m_bt_bad is not None
    # Disabled CPPI clamps to ceiling
    r_dis, _, m_dis = await apply_readonly_cppi_sizing(
        session=db_session,
        symbol="EURUSD",
        account_equity=10000.0,
        risk_pct=2.0,
        risk_ceiling=1.2,
        risk_cfg={"cppi_governor": {"enabled": False}},
        settings_dict={},
        is_paper=True,
        is_backtest_run=False,
    )
    assert r_dis == 1.2 and m_dis is None
    # Repo exception falls back defensively (0.50x) & boost raises ceiling up to hard cap
    bad_repo = MagicMock()
    bad_repo.get_system_config_value = AsyncMock(side_effect=RuntimeError("db down"))
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=bad_repo):
        r_err, _, m_err = await apply_readonly_cppi_sizing(
            session=db_session,
            symbol="EURUSD",
            account_equity=10000.0,
            risk_pct=1.0,
            risk_ceiling=1.0,
            risk_cfg={"cppi_governor": cfg_model},
            settings_dict={},
            is_paper=True,
            is_backtest_run=False,
            as_of=now,
        )
    assert r_err == pytest.approx(0.50) and m_err is not None
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=None):
        r_boost, c_boost, _ = await apply_readonly_cppi_sizing(
            session=db_session,
            symbol="EURUSD",
            account_equity=10000.0,
            risk_pct=3.0,
            risk_ceiling=3.0,
            risk_cfg={"cppi_governor": cfg_model},
            settings_dict={"trading": {"timesfm": {"sizing": {"hard_single_trade_cap_pct": 3.5}}}},
            is_paper=True,
            is_backtest_run=False,
            as_of=now,
        )
    assert r_boost == pytest.approx(3.5) and c_boost == pytest.approx(3.5)

    # 5. _daily_heat_checks.py + _drawdown_mtm_helpers.py + _risk_gate_heat_wiring.py branches
    gate_unconf = RiskGate({"trading": {"risk": {"max_daily_new_entry_heat_pct": "bad"}}})
    assert gate_unconf.max_daily_new_entry_heat_pct is None
    dummy_sz = SizingResult(
        "EURUSD", "buy", 1.1, 1.09, 1.12, 10000.0, 1.0, 100.0, 0.01, 100.0, 10.0, 0.1, 0.1, 2.0, True
    )
    ok_sim, _ = await gate_unconf.portfolio_checks.check_daily_new_entry_heat(db_session, dummy_sz, is_backtest=True)
    assert ok_sim is True
    ok_u, _ = await gate_unconf.portfolio_checks.check_daily_new_entry_heat(db_session, dummy_sz)
    assert ok_u is False  # raw_cap="bad" in settings -> fail-closed
    gate_zero = RiskGate({"trading": {"risk": {"max_daily_new_entry_heat_pct": 0.0}}})
    assert (await gate_zero.portfolio_checks.check_daily_new_entry_heat(db_session, dummy_sz))[0] is False
    gate_ok = RiskGate({"trading": {"risk": {"max_daily_new_entry_heat_pct": 6.5}}})
    bad_sz = SizingResult(
        "EURUSD", "buy", 1.1, 1.09, 1.12, 10000.0, -1.0, 100.0, 0.01, 100.0, 10.0, 0.1, 0.1, 2.0, True
    )
    assert (await gate_ok.portfolio_checks.check_daily_new_entry_heat(db_session, bad_sz))[0] is False
    gate_missing_port = RiskGate(
        {"trading": {"risk": {"max_daily_new_entry_heat_pct": 6.5}}}, data_provider=SimpleNamespace()
    )
    assert (await gate_missing_port.portfolio_checks.check_daily_new_entry_heat(db_session, dummy_sz))[0] is False
    none_repo = MagicMock(spec=DailyNewEntryHeatPort)
    none_repo.get_daily_new_entry_heat_pct = AsyncMock(return_value=None)
    gate_nr = RiskGate({"trading": {"risk": {"max_daily_new_entry_heat_pct": 6.5}}}, data_provider=none_repo)
    assert (await gate_nr.portfolio_checks.check_daily_new_entry_heat(db_session, dummy_sz))[0] is False
    apply_parameter_update(gate_nr, {"cppi_governor": {"enabled": True}})
    assert gate_nr.settings["trading"]["risk"]["cppi_governor"]["enabled"] is True

    # Behavioral quarantine helper branches
    q_prov = MagicMock()
    q_prov.list_user_preferences_by_prefix = AsyncMock(
        return_value=[
            {
                "key": "quarantine_revenge",
                "value": json.dumps({"cooldown_until": (now + timedelta(hours=1)).isoformat()}),
            }
        ]
    )
    gate_q = RiskGate({}, data_provider=q_prov)
    assert (await check_behavioral_quarantine(gate_q, db_session, as_of=now))[0] is False
    q_prov.list_user_preferences_by_prefix = AsyncMock(return_value=[{"key": "q", "value": "{bad"}])
    assert (await check_behavioral_quarantine(gate_q, db_session, as_of=now))[0] is False
    q_prov.list_user_preferences_by_prefix = AsyncMock(
        return_value=[{"key": "q", "value": json.dumps({"cooldown_until": "bad-dt"})}]
    )
    assert (await check_behavioral_quarantine(gate_q, db_session, as_of=now))[0] is False

    # Live MTM drawdown helper branches
    mt5_none = MagicMock(get_open_positions=AsyncMock(return_value=None))
    assert (await compute_live_unrealized_mtm_pnl(mt5_client=mt5_none, explicit_is_paper=False, label="Weekly"))[
        0
    ] is False
    mt5_nan = MagicMock(get_open_positions=AsyncMock(return_value=[{"profit": float("nan")}]))
    assert (await compute_live_unrealized_mtm_pnl(mt5_client=mt5_nan, explicit_is_paper=False, label="Weekly"))[
        0
    ] is False
    mt5_err = MagicMock(get_open_positions=AsyncMock(side_effect=RuntimeError("mt5 down")))
    assert (await compute_live_unrealized_mtm_pnl(mt5_client=mt5_err, explicit_is_paper=False, label="Weekly"))[
        0
    ] is False
    assert (await compute_live_unrealized_mtm_pnl(mt5_client=None, explicit_is_paper=False, label="Weekly"))[0] is False

    # 6. _risk_daily_heat_query.py live equity + unlinked outcome + unlinked order + corrupt paper fail-closed
    db_session.add(EquityDrawdownSnapshot(timestamp=now, equity=10000.0, balance=10000.0))
    db_session.add(
        Position(
            symbol="EURUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.10,
            sl=1.09,
            opened_at=now - timedelta(minutes=10),
            status="open",
            is_paper=False,
        )
    )
    db_session.add(
        TradeOutcome(
            symbol="GBPUSD",
            direction="buy",
            opened_at=now - timedelta(minutes=5),
            closed_at=now,
            pnl_usd=-50.0,
        )
    )
    db_session.add(
        Order(
            id="ord-live-unlinked",
            client_order_id="CL-UNLINKED",
            symbol="EURUSD",
            order_type="LIMIT",
            direction="BUY",
            requested_price=1.10,
            requested_volume=0.1,
            stop_loss=1.09,
            status=OrderStatus.SUBMITTED,
            is_paper=False,
            created_at=now - timedelta(minutes=2),
        )
    )
    await db_session.commit()
    repo_live = SqlAlchemyRiskRepository(db_session, settings={"trading": {"risk": {"risk_percent_per_trade": 1.0}}})
    lh = await repo_live.get_daily_new_entry_heat_pct(
        is_paper=False, today_start=now.replace(hour=0, minute=0), session=db_session
    )
    # 1.0% (pos) + 1.0% (unlinked outcome fallback) + 1.0% (unlinked order) = 3.0%
    assert lh == pytest.approx(3.0, abs=1e-4)

    # Corrupt negative initial_risk_pct -> fail-closed None
    db_session.add(
        PaperTradeRecord(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1,
            stop_loss=1.09,
            take_profit=1.12,
            initial_risk_pct=-2.0,
            risk_pct=-2.0,
            opened_at=now - timedelta(minutes=1),
            status="open",
        )
    )
    await db_session.commit()
    assert (
        await repo_live.get_daily_new_entry_heat_pct(
            is_paper=True, today_start=now.replace(hour=0, minute=0), session=db_session
        )
        is None
    )

    # 7. cppi_nav_sync.py live MT5 deals + error + invalid equity branches
    class _TxCtx2:
        async def __aenter__(self) -> Any:
            return db_session

        async def __aexit__(self, *_exc: object) -> None:
            return None

    async def _up2(*, key: str, value: str, tx: Any) -> None:
        await SystemConfig.upsert(tx, key=key, value=value, description="sync2")

    async def _cm2(*, tx: Any) -> None:
        await tx.commit()

    store2 = MagicMock(spec=SchedulerCycleStorePort)
    store2.open_tx = lambda read_only=False: _TxCtx2()
    store2.upsert_system_config = AsyncMock(side_effect=_up2)
    store2.commit_tx = AsyncMock(side_effect=_cm2)
    container = ServiceContainer.get_instance()
    prev_s = container.get("scheduler_cycle_store") if container.has("scheduler_cycle_store") else None
    container.register_instance("scheduler_cycle_store", store2)
    try:
        fake_mt5_ok = SimpleNamespace(
            history_deals_get=lambda _s, _e: [{"type": DEAL_TYPE_BALANCE, "ticket": 99, "profit": 500.0}]
        )
        with patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo_live):
            s_live = await refresh_cppi_nav_state(is_paper=False, mt5_client=fake_mt5_ok, now_utc=now)
            assert s_live is not None and s_live["last_balance_deal_ticket"] == 99
            assert await refresh_cppi_nav_state(is_paper=False, equity_override=-10.0, now_utc=now) is None
        with patch("monika.domain.ports.get_default_risk_data_provider", return_value=None):
            assert await refresh_cppi_nav_state(is_paper=False, now_utc=now) is None
        fake_mt5_err = SimpleNamespace(history_deals_get=MagicMock(side_effect=RuntimeError("rpc err")))
        with patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo_live):
            s_live_err = await refresh_cppi_nav_state(is_paper=False, mt5_client=fake_mt5_err, now_utc=now)
            assert s_live_err is None
        fake_mt5_none = SimpleNamespace(history_deals_get=MagicMock(return_value=None))
        with patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo_live):
            assert await refresh_cppi_nav_state(is_paper=False, mt5_client=fake_mt5_none, now_utc=now) is None
        fake_mt5_empty = SimpleNamespace(history_deals_get=MagicMock(return_value=()))
        with patch("monika.domain.ports.get_default_risk_data_provider", return_value=repo_live):
            s_live_empty = await refresh_cppi_nav_state(is_paper=False, mt5_client=fake_mt5_empty, now_utc=now)
            assert s_live_empty is not None
    finally:
        if prev_s is not None:
            container.register_instance("scheduler_cycle_store", prev_s)
