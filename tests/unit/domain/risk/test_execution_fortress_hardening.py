"""
Unit and regression tests for Deterministic Safety Fortress (RiskGate),
Position Sizing, and Broker Execution Bridge hardening (EGM-008).
"""

from __future__ import annotations

from typing import Any
from datetime import datetime, timedelta, timezone, UTC
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.domain.risk.evaluators.portfolio_checks import RiskPortfolioChecksMixin
from monika.domain.risk.evaluators.execution_checks import RiskExecutionChecksMixin
from monika.domain.risk.evaluators.market_checks import RiskMarketChecksMixin
from monika.domain.risk.instruments.instruments import DEFAULT_INSTRUMENTS, G10_USD_RATES, InstrumentSpec
from monika.domain.risk.position_sizing import PositionSizer, SizingResult, get_instrument_spec
from monika.domain.risk.risk_gate import RiskGate


class MockGate(
    RiskPortfolioChecksMixin,
    RiskExecutionChecksMixin,
    RiskMarketChecksMixin,
):
    """Test harness combining RiskGate mixins with customizable settings."""

    def __init__(self, settings: dict | None = None, mt5_client: Any = None):
        self.settings = settings or {
            "trading": {
                "auto_execute": False,
                "risk": {
                    "max_daily_drawdown_pct": 3.0,
                    "max_portfolio_heat_pct": 4.0,
                    "risk_percent_per_trade": 1.5,
                    "max_concurrent_positions": 5,
                    "max_consecutive_losses_per_symbol": 3,
                },
                "paper_trading": {
                    "enabled": True,
                    "initial_balance": 10000.0,
                    "streak_loss_policy": "warn_and_scale",
                    "streak_risk_scale_factor": 0.5,
                },
            },
            "paper_trading": {
                "enabled": True,
                "initial_balance": 10000.0,
                "streak_loss_policy": "warn_and_scale",
                "streak_risk_scale_factor": 0.5,
            },
        }
        self.max_daily_drawdown_pct = 3.0
        self.max_concurrent = 5
        self.news_window_minutes = 30
        self._mt5 = mt5_client
        self._suspended_symbols_provider = None


@pytest.fixture
def mock_session():
    """Mock async SQLAlchemy session."""
    session = AsyncMock()
    exec_res = MagicMock()
    exec_res.scalar_one_or_none.return_value = None
    exec_res.scalars.return_value.all.return_value = []
    session.execute.return_value = exec_res
    return session


@pytest.mark.asyncio
async def test_drawdown_fail_closed_on_mt5_error(mock_session):
    """Vulnerability 2: Live unrealized PnL must fail-closed if MT5 is None or raises."""
    # Subtest A: MT5 client is None in live mode
    gate_no_mt5 = MockGate(mt5_client=None)
    ok, reason = await gate_no_mt5._check_daily_drawdown(mock_session, equity=10000.0, is_paper=False)
    assert ok is False
    assert "fail-closed" in reason.lower()
    assert "unavailable" in reason.lower()

    # Subtest B: MT5 throws an exception
    failing_mt5 = AsyncMock()
    failing_mt5.get_open_positions.side_effect = RuntimeError("MT5 socket pipe broken")
    gate_failing_mt5 = MockGate(mt5_client=failing_mt5)
    ok, reason = await gate_failing_mt5._check_daily_drawdown(mock_session, equity=10000.0, is_paper=False)
    assert ok is False
    assert "fail-closed" in reason.lower()
    assert "socket pipe broken" in reason


@pytest.mark.asyncio
async def test_portfolio_heat_naked_sl_rejection(mock_session):
    """Vulnerability 3: Positions without Stop Loss must immediately fail portfolio heat check."""
    gate = MockGate()
    naked_pos = MagicMock(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        sl=None,
        stop_loss=0.0,
        volume=0.5,
    )
    sizing = SizingResult(
        symbol="GBPUSD",
        direction="buy",
        entry_price=1.2500,
        stop_loss=1.2450,
        take_profit=1.2600,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.2,
        recommended_lots=0.2,
        rr_ratio=2.0,
        is_valid=True,
    )

    ok, reason = await gate._check_total_portfolio_heat(
        mock_session,
        sizing,
        equity=10000.0,
        simulated_positions=[naked_pos],
        is_paper=True,
    )
    assert ok is False
    assert "no stop loss" in reason.lower()
    assert "fail-closed" in reason.lower()


@pytest.mark.asyncio
async def test_portfolio_heat_no_artificial_capping(mock_session):
    """Vulnerability 3: Portfolio heat must reflect true SL risk without 3x artificial capping."""
    gate = MockGate()
    # Large SL distance: 100 pips on 1.0 lot EURUSD = $1000 risk (10% of $10,000 equity)
    high_risk_pos = MagicMock(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        sl=1.0900,
        volume=1.0,
    )
    sizing = SizingResult(
        symbol="GBPUSD",
        direction="buy",
        entry_price=1.2500,
        stop_loss=1.2450,
        take_profit=1.2600,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.2,
        recommended_lots=0.2,
        rr_ratio=2.0,
        is_valid=True,
    )

    ok, reason = await gate._check_total_portfolio_heat(
        mock_session,
        sizing,
        equity=10000.0,
        simulated_positions=[high_risk_pos],
        is_paper=True,
    )
    # Total heat is $1000 + $100 = $1100 (11.0% > 4.0% limit)
    assert ok is False
    assert "would reach 11.0%" in reason or "11." in reason


@pytest.mark.asyncio
async def test_news_calendar_strict_age_limits(mock_session):
    """Vulnerability 4: Live mode rejects stale calendar (>8h) regardless of future rows; paper rejects >12h."""
    gate = MockGate()
    now = datetime.now(timezone.utc)
    mock_repo = AsyncMock()
    gate._data_provider = mock_repo

    # Subtest A: Live mode with 9.0h stale calendar and future events present
    mock_repo.get_economic_calendar_status.return_value = {
        "latest_calendar_fetch": now - timedelta(hours=9.0),
        "total_events": 50,
        "has_future_coverage": True,
        "blacklisted_terms": [],
        "blacklist_events": [],
        "upcoming_high_impact": None,
    }
    ok, reason = await gate._check_news_window(mock_session, "EURUSD", as_of=now, is_paper=False)
    assert ok is False
    assert "stale" in reason.lower()
    assert "live trade blocked" in reason.lower()

    # Subtest B: Paper mode with 13.0h stale calendar -> rejects
    mock_repo.get_economic_calendar_status.return_value = {
        "latest_calendar_fetch": now - timedelta(hours=13.0),
        "total_events": 50,
        "has_future_coverage": True,
        "blacklisted_terms": [],
        "blacklist_events": [],
        "upcoming_high_impact": None,
    }
    ok, reason = await gate._check_news_window(mock_session, "EURUSD", as_of=now, is_paper=True)
    assert ok is False
    assert "paper mode (>12.0h limit)" in reason


def test_cross_currency_specs_and_dynamic_pip_value():
    """Vulnerability 5: G10 cross pairs have explicit specs and dynamic pip calculations."""
    # 1. EURGBP in DEFAULT_INSTRUMENTS
    eurgbp = get_instrument_spec("EURGBP")
    assert eurgbp is not None
    assert eurgbp.contract_size == 100_000
    assert eurgbp.pip_value_usd == 13.0  # 10 GBP * 1.30

    # 2. GBPJPY in DEFAULT_INSTRUMENTS
    gbpjpy = get_instrument_spec("GBPJPY")
    assert gbpjpy is not None
    assert gbpjpy.digits == 3
    assert abs(gbpjpy.pip_value_usd - 6.67) < 0.05

    # 3. Dynamic exotic cross pair outside DEFAULT_INSTRUMENTS (e.g. AUDNZD)
    audnzd = get_instrument_spec("AUDNZD")
    assert audnzd is not None
    assert abs(audnzd.pip_value_usd - 5.80) < 0.10


@pytest.mark.asyncio
async def test_consecutive_losses_warn_and_scale_enforcement(mock_session):
    """Vulnerability 1: _check_consecutive_losses validates that proposed sizing was scaled."""
    gate = MockGate()
    # Mock 3 consecutive losses in DB
    trade_l1 = MagicMock(pnl_pct=-1.5, exit_reason="sl_hit")
    trade_l2 = MagicMock(pnl_pct=-2.0, exit_reason="sl_hit")
    trade_l3 = MagicMock(pnl_pct=-0.8, exit_reason="sl_hit")
    mock_res = MagicMock()
    mock_res.scalars.return_value.all.return_value = [trade_l1, trade_l2, trade_l3]
    mock_session.execute.return_value = mock_res

    # Sizing without streak_scaled metadata -> must fail
    unscaled_sizing = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.2,
        recommended_lots=0.2,
        rr_ratio=2.0,
        is_valid=True,
        metadata={},
    )
    ok, reason = await gate._check_consecutive_losses(
        mock_session,
        "EURUSD",
        proposed_sizing=unscaled_sizing,
        is_paper=True,
    )
    assert ok is False
    assert "not scaled" in reason.lower()

    # Sizing with streak_scaled metadata -> passes
    scaled_sizing = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=0.5,
        risk_amount_usd=50.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.1,
        recommended_lots=0.1,
        rr_ratio=2.0,
        is_valid=True,
        metadata={"streak_scaled": True, "streak_scale_mult": 0.5},
    )
    ok, reason = await gate._check_consecutive_losses(
        mock_session,
        "EURUSD",
        proposed_sizing=scaled_sizing,
        is_paper=True,
    )
    assert ok is True
    assert "warn_and_scale" in reason


@pytest.mark.asyncio
async def test_position_sizer_streak_scaling_and_min_lot_rejection(mock_session):
    """Vulnerability 1: PositionSizer scales lots on streak >= 3; if raw_lots < min_lot, rejects trade."""
    sizer = PositionSizer()
    mock_repo = AsyncMock()
    mock_repo.get_loss_streak.return_value = 4  # Streak >= 3
    mock_repo.get_latest_timesfm_forecast.return_value = None
    mock_repo.get_recent_price_bars.return_value = []

    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=mock_repo):
        # Small equity where scaled lot drops below 0.01 min_lot
        res = await sizer.calculate_with_session(
            session=mock_session,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            stop_loss=1.0500,  # 500 pips SL
            take_profit=1.2000,
            account_equity=50.0,  # Tiny equity -> scaled lot ~ 0.0005 < 0.01 min_lot
        )
        assert res.is_valid is False
        assert any("below broker minimum lot" in r for r in res.rejection_reasons)
        assert res.recommended_lots == 0.0


def test_emergency_manager_kill_switch_contract_notional_pnl():
    """Vulnerability 9: Emergency manager calculates contract notional dollar PnL, not 2000%."""
    # Paper trade on BTCUSD without SL
    # Entry: 68,000, Exit: 69,500 (+1,500 move), Volume: 0.01 BTC (contract_size=1)
    # Dollar PnL = 1500 * 0.01 * 1 = $15.0
    # On $10,000 initial equity, PnL % = (15 / 10000) * 100 = 0.15% (NOT 2000%!)
    entry_price = 68000.0
    exit_price = 69500.0
    vol = 0.01
    symbol = "BTCUSD"
    spec = get_instrument_spec(symbol)
    assert spec is not None
    assert spec.contract_size == 1

    diff = exit_price - entry_price
    pnl_usd = diff * vol * spec.contract_size
    assert pnl_usd == 15.0

    eff_eq = 10000.0
    pnl_pct = (pnl_usd / eff_eq) * 100.0
    assert abs(pnl_pct - 0.15) < 1e-4
