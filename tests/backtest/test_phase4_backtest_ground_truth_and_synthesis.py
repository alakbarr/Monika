"""Regression tests for Phase 4 ground-truth 24h updates, synthesis AST metadata validation, and backtest parity."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.backtest.point_in_time_engine import PointInTimeBacktestEngine
from monika.application.scheduler.cycle_scheduler import CycleScheduler
from monika.application.scheduler.strategy_synthesis_scheduler import StrategySynthesisScheduler
from monika.application.scheduler.synthesis_validator import validate_code_safety_detailed
from monika.domain.risk.position_sizing import SizingResult
from monika.infrastructure.database.models import PriceOHLCV


def test_synthesis_validator_rejects_typos_and_invalid_factor_family() -> None:
    bad_typo = """
from monika.application.analysis.strategies.base_strategy import EdgeStrategy
class BadStrat(EdgeStrategy):
    strategy_id = "s1"
    compatible_regines = {"TREND"}
    async def evaluate(self, session, symbol, settings):
        return None
"""
    ok, reason = validate_code_safety_detailed(bad_typo)
    assert ok is False
    assert "compatible_regines" in reason

    bad_family = """
from monika.application.analysis.strategies.base_strategy import EdgeStrategy
class BadFamStrat(EdgeStrategy):
    strategy_id = "s2"
    factor_family = "astrology"
    async def evaluate(self, session, symbol, settings):
        return None
"""
    ok_fam, reason_fam = validate_code_safety_detailed(bad_family)
    assert ok_fam is False
    assert "factor_family" in reason_fam

    good_code = """
from monika.application.analysis.strategies.base_strategy import EdgeStrategy
class GoodStrat(EdgeStrategy):
    strategy_id = "s3"
    applicable_symbols = {"EURUSD"}
    compatible_regimes = {"TREND"}
    factor_family = "trend"
    async def evaluate(self, session, symbol, settings):
        return None
"""
    ok_good, reason_good = validate_code_safety_detailed(good_code)
    assert ok_good is True, reason_good


def test_run_backtest_sandbox_scales_sharpe_by_window_days() -> None:
    sched = StrategySynthesisScheduler({})
    returns = [0.01, 0.015, -0.005, 0.02, 0.012, -0.003, 0.014, 0.018]
    # 8 trades over 365 days -> trades_per_year = 8 (much smaller annualization factor than 252)
    m_365 = sched.run_backtest_sandbox(MagicMock(), "EURUSD", simulated_returns=returns, window_days=365.0)
    # 8 trades over 30 days -> trades_per_year ~= 97.33
    m_30 = sched.run_backtest_sandbox(MagicMock(), "EURUSD", simulated_returns=returns, window_days=30.0)
    assert m_365["sharpe"] < m_30["sharpe"]


@pytest.mark.asyncio
async def test_cycle_scheduler_ground_truth_updates_both_4h_and_24h() -> None:
    now = datetime.now(timezone.utc)
    analysis = SimpleNamespace(
        symbol="EURUSD",
        decision="BUY",
        generated_at=now - timedelta(hours=26),
        price_at_analysis=1.0800,
        price_4h_after=None,
        direction_correct_4h=None,
        price_24h_after=None,
        direction_correct_24h=None,
    )
    bar_4h = SimpleNamespace(timestamp=analysis.generated_at + timedelta(hours=4), close=1.0830)
    bar_24h = SimpleNamespace(timestamp=analysis.generated_at + timedelta(hours=24), close=1.0790)

    res_pending = MagicMock()
    res_pending.scalars.return_value.all.return_value = [analysis]
    res_4h = MagicMock()
    res_4h.scalars.return_value.all.return_value = [bar_4h]
    res_24h = MagicMock()
    res_24h.scalars.return_value.all.return_value = [bar_24h]
    res_closed = MagicMock()
    res_closed.all.return_value = []

    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(side_effect=[res_pending, res_4h, res_24h, res_closed])

    with patch("monika.application.scheduler.cycle_scheduler.get_session") as mock_gs:
        mock_gs.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_gs.return_value.__aexit__ = AsyncMock(return_value=False)
        sched = CycleScheduler.__new__(CycleScheduler)
        await sched._update_analysis_ground_truth()

    assert analysis.direction_correct_4h is True
    assert analysis.price_4h_after == 1.0830
    assert analysis.direction_correct_24h is False
    assert analysis.price_24h_after == 1.0790


@pytest.mark.asyncio
async def test_backtest_engine_tie_break_neutral_and_enforces_risk_gate_with_parity_fields() -> None:
    start = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    end = datetime(2026, 6, 1, 6, 0, tzinfo=timezone.utc)
    engine = PointInTimeBacktestEngine(
        start_date=start,
        end_date=end,
        settings={"trading": {"asset_universe": ["EURUSD"], "risk": {"intraday_max_sl_adr_pct": 0.75}}},
        mode="full",
        step_hours=6,
    )

    bar = PriceOHLCV(
        symbol="EURUSD",
        timeframe="H1",
        open=1.1000,
        high=1.1040,
        low=1.0980,
        close=1.1020,
        volume=100.0,
        timestamp=start - timedelta(hours=1),
    )
    bar_step2 = PriceOHLCV(
        symbol="EURUSD",
        timeframe="H1",
        open=1.1010,
        high=1.1045,
        low=1.0990,
        close=1.1025,
        volume=100.0,
        timestamp=start + timedelta(hours=5),
    )
    next_bar = PriceOHLCV(
        symbol="EURUSD",
        timeframe="H1",
        open=1.1020,
        high=1.1050,
        low=1.1000,
        close=1.1030,
        volume=100.0,
        timestamp=start + timedelta(hours=6),
    )
    mock_session = AsyncMock()
    res_bar = MagicMock()
    res_bar.scalar_one_or_none.side_effect = [bar, bar_step2, next_bar]
    res_bar.scalars.return_value.all.side_effect = [[bar], [bar_step2], [next_bar]]
    mock_session.execute = AsyncMock(return_value=res_bar)

    # First check tie case: buy == sell (16 == 16) with dominant_direction='neutral' -> MUST NOT trade!
    gate_calls = []

    async def spy_gate_check(**kwargs):
        gate_calls.append(kwargs)
        return SimpleNamespace(approved=True, rejection_reasons=[])

    engine.gate = SimpleNamespace(check=AsyncMock(side_effect=spy_gate_check))
    sizing_ok = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1020,
        stop_loss=1.0945,
        take_profit=1.1155,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0075,
        sl_distance_pips=75.0,
        pip_value_per_lot=10.0,
        raw_lots=0.13,
        recommended_lots=0.13,
        rr_ratio=1.8,
        is_valid=True,
    )
    with (
        patch("monika.application.backtest.point_in_time_engine.get_session") as mock_gs,
        patch(
            "monika.application.analysis.calculators.confluence_calculator.calculate_confluence",
            new=AsyncMock(
                side_effect=[
                    {"buy_potential_score": 16, "sell_potential_score": 16, "dominant_direction": "neutral"},
                    {"buy_potential_score": 16, "sell_potential_score": 10, "dominant_direction": "buy"},
                ]
            ),
        ),
        patch(
            "monika.application.analysis.calculators.unified_threshold_calculator.compute_unified_confluence_threshold",
            new=AsyncMock(return_value=(14, "ok")),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            new=AsyncMock(return_value={"regime": "TREND", "volatility_chop": {"chop_block": False}}),
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new=AsyncMock(return_value={"adr": 0.0100, "target_sl_max_distance": 0.0075}),
        ),
        patch.object(engine.sizer, "calculate_with_session", new=AsyncMock(return_value=sizing_ok)),
    ):
        mock_gs.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_gs.return_value.__aexit__ = AsyncMock(return_value=False)
        await engine._run_full_mode()

    # Step 1 tie skipped; Step 2 executed 1 trade -> 1 RiskGate check by default with analysis & daily pnl!
    assert len(engine.trades) == 1
    assert engine.trades[0].stop_loss == pytest.approx(1.1020 - 0.0075)
    assert engine.trades[0].take_profit == pytest.approx(1.1020 + 0.0075 * 1.8)
    assert len(gate_calls) == 1
    assert gate_calls[0]["analysis"].confluence_score == 16
    assert "simulated_daily_pnl" in gate_calls[0]
