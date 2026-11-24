"""
Test suite verifying fail-closed invariants across all 35+ checks in RiskGate.

Every check in the Fortress must fail closed:
1. Missing, NaN, None, or zero critical data must REJECT the trade.
2. Any unexpected exception during check evaluation must be caught and REJECT the trade.
3. Pre-checks (kill switch, exit direction, live equity) must REJECT before evaluating entries.
4. Exit gate (evaluate_exit) must reject unknown positions or oversized volumes.
"""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.risk_gate import RiskGate, RiskVerdict


def _base_settings() -> dict:
    return {
        "trading": {
            "decision_mode": "hybrid",
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "risk": {
                "risk_percent_per_trade": 1.0,
                "max_lot_size": 5.0,
                "min_lot_size": 0.01,
                "max_concurrent_positions": 5,
                "max_portfolio_heat_pct": 10.0,
                "max_daily_drawdown_pct": 3.0,
                "max_weekly_drawdown_pct": 6.0,
                "max_daily_trades": 20,
                "min_rr_ratio": 2.0,
                "vix_pause_threshold": 40.0,
                "vix_defensive_threshold": 30.0,
            },
        }
    }


def _valid_sizing(symbol: str = "EURUSD", direction: str = "buy") -> SizingResult:
    return SizingResult(
        symbol=symbol,
        direction=direction,
        entry_price=1.1000,
        stop_loss=1.0980,
        take_profit=1.1040,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0020,
        sl_distance_pips=20.0,
        pip_value_per_lot=10.0,
        raw_lots=0.10,
        recommended_lots=0.10,
        rr_ratio=2.0,
        is_valid=True,
        rejection_reasons=[],
    )


# ---------------------------------------------------------------------------
# 1. Pre-Check Rejections (Exit Action, Kill Switch, Live Equity)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_risk_gate_rejects_exit_action_in_entry_gate():
    gate = RiskGate(_base_settings())
    sizing = _valid_sizing()

    for exit_dir in ("close", "exit", "flatten", "CLOSE", " EXIT "):
        verdict = await gate.evaluate(
            session=None,
            symbol="EURUSD",
            direction=exit_dir,
            sizing=sizing,
            account_equity=10000.0,
        )
        assert verdict.approved is False
        assert "exit_action_in_entry_gate" in verdict.checks_failed


@pytest.mark.asyncio
async def test_risk_gate_rejects_when_disk_kill_switch_active():
    gate = RiskGate(_base_settings())
    sizing = _valid_sizing()

    # Callback returning True
    gate._kill_switch_callback = lambda: True
    verdict = await gate.evaluate(
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=sizing,
        account_equity=10000.0,
    )
    assert verdict.approved is False
    assert "disk_kill_switch_active" in verdict.checks_failed

    # Callback raising exception must also fail closed
    def _broken_cb():
        raise RuntimeError("Kill switch check failure")

    gate._kill_switch_callback = _broken_cb
    verdict2 = await gate.evaluate(
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=sizing,
        account_equity=10000.0,
    )
    assert verdict2.approved is False
    assert "disk_kill_switch_active" in verdict2.checks_failed


@pytest.mark.asyncio
async def test_risk_gate_rejects_live_equity_unavailable():
    live_settings = _base_settings()
    live_settings["trading"]["paper_trading"]["enabled"] = False
    gate = RiskGate(live_settings)
    sizing = _valid_sizing()

    for bad_equity in (None, 0.0, -100.0, float("nan"), float("inf"), float("-inf")):
        verdict = await gate.evaluate(
            session=None,
            symbol="EURUSD",
            direction="buy",
            sizing=sizing,
            account_equity=bad_equity,
            is_paper=False,
        )
        assert verdict.approved is False
        assert "live_equity_unavailable" in verdict.checks_failed


# ---------------------------------------------------------------------------
# 2. Check Exception Fail-Closed Matrix
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method_name,check_name",
    [
        ("_check_daily_trade_count", "daily_trade_count"),
        ("_check_not_paused", "trading_not_paused"),
        ("_check_edge_status_not_paused", "edge_status_not_paused"),
        ("_check_vix_threshold", "vix_threshold"),
        ("_check_flash_crash_cooldown", "flash_crash_cooldown"),
        ("_check_sizing_valid", "sizing_valid"),
        ("_check_lot_size", "lot_size"),
        ("_check_daily_drawdown", "daily_drawdown"),
        ("_check_weekly_drawdown", "weekly_drawdown"),
        ("_check_max_positions", "max_concurrent_positions"),
        ("_check_no_duplicate", "no_duplicate_symbol"),
        ("_check_total_portfolio_heat", "portfolio_heat"),
        ("assess_weekend_gap_risk", "weekend_proximity"),
        ("_check_rollover_window", "rollover_window"),
        ("_check_post_loss_cooldown", "post_sl_cooldown"),
        ("_check_news_window", "news_window"),
        ("_check_correlation", "correlation_exposure"),
        ("_check_consecutive_losses", "consecutive_losses"),
        ("_check_data_freshness", "data_freshness"),
        ("_check_timesfm_expectancy", "timesfm_expectancy"),
        ("_check_schmitt_regime", "schmitt_regime"),
        ("_check_macro_regime", "macro_regime"),
        ("_check_vpin_toxicity", "vpin_toxicity"),
        ("_check_adv_liquidity", "adv_liquidity_floor"),
        ("_check_copula_tail_risk", "copula_tail_risk"),
        ("_check_evidence_gate", "evidence_gate"),
        ("_check_bounded_mandate", "bounded_mandate"),
        ("_check_min_rr_ratio", "min_rr_ratio"),
        ("_check_max_spread", "max_spread"),
    ],
)
async def test_risk_gate_individual_check_exception_fails_closed(
    method_name: str, check_name: str, db_session, monkeypatch: pytest.MonkeyPatch
):
    """
    If ANY internal check raises an unexpected exception (DB crash, network timeout,
    type error), RiskGate must catch it, log it, append to checks_failed, and
    reject the trade with approved=False.
    """
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    gate = RiskGate(_base_settings())
    sizing = _valid_sizing()

    # Mock the specific check method to return a coroutine that raises
    async def _failing_check(*args, **kwargs):
        raise RuntimeError(f"Simulated hardware/network failure in {check_name}")

    setattr(gate, method_name, _failing_check)

    verdict = await gate.evaluate(
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=sizing,
        account_equity=10000.0,
    )

    assert verdict.approved is False
    assert check_name in verdict.checks_failed
    assert any(f"[{check_name}] Check error" in r for r in verdict.rejection_reasons)


# ---------------------------------------------------------------------------
# 3. Direct Fail-Closed Conditions (Corrupt/Missing Input)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_risk_gate_sizing_and_lot_checks_fail_closed():
    gate = RiskGate(_base_settings())

    # 1. Invalid sizing result
    bad_sizing = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.1100,
        take_profit=1.1040,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=0.0,
        sl_distance_price=0.0100,
        sl_distance_pips=100.0,
        pip_value_per_lot=10.0,
        raw_lots=0.0,
        recommended_lots=0.0,
        rr_ratio=0.0,
        is_valid=False,
        rejection_reasons=["SL inverted"],
    )
    ok_sz, reason_sz = await gate._check_sizing_valid(bad_sizing)
    assert ok_sz is False
    assert "Invalid sizing" in reason_sz

    # 2. None sizing
    ok_sz_none, _ = await gate._check_sizing_valid(None)
    assert ok_sz_none is False

    # 3. Zero lot size
    ok_lot, reason_lot = await gate._check_lot_size(bad_sizing)
    assert ok_lot is False
    assert "non-finite, zero, or negative" in reason_lot

    # 4. Lot size exceeding maximum
    huge_sizing = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0980,
        take_profit=1.1040,
        account_equity=10000.0,
        risk_percent=10.0,
        risk_amount_usd=1000.0,
        sl_distance_price=0.0020,
        sl_distance_pips=20.0,
        pip_value_per_lot=10.0,
        raw_lots=150.0,
        recommended_lots=150.0,  # Max is 100.0
        rr_ratio=2.0,
        is_valid=True,
        rejection_reasons=[],
    )
    ok_huge, reason_huge = await gate._check_lot_size(huge_sizing)
    assert ok_huge is False
    assert "exceeds" in reason_huge or "ceiling" in reason_huge

    # 5. R:R ratio below minimum
    low_rr_sizing = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0980,
        take_profit=1.1020,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0020,
        sl_distance_pips=20.0,
        pip_value_per_lot=10.0,
        raw_lots=0.10,
        recommended_lots=0.10,
        rr_ratio=1.0,  # Min is 2.0
        is_valid=True,
        rejection_reasons=[],
    )
    ok_rr, reason_rr = await gate._check_min_rr_ratio(low_rr_sizing)
    assert ok_rr is False
    assert "below minimum" in reason_rr


@pytest.mark.asyncio
async def test_risk_gate_drawdown_checks_fail_closed():
    gate = RiskGate(_base_settings())

    # Daily drawdown limit is 3.0% (300 USD on 10,000)
    # When simulated daily pnl is -400, daily drawdown is 4% -> must reject
    ok_dd, reason_dd = await gate._check_daily_drawdown(
        session=None,
        equity=10000.0,
        simulated_daily_pnl=-400.0,
        is_backtest=True,
    )
    assert ok_dd is False
    assert "daily drawdown" in reason_dd.lower()


# ---------------------------------------------------------------------------
# 4. Exit Gate Fail-Closed (evaluate_exit)
# ---------------------------------------------------------------------------
def test_risk_gate_exit_gate_fails_closed():
    gate = RiskGate(_base_settings())

    # 1. Non-positive exit volume
    verdict_neg = gate.evaluate_exit(
        symbol="EURUSD",
        close_lots=-0.1,
        open_position_volume=1.0,
    )
    assert verdict_neg.approved is False
    assert "invalid_exit_volume" in verdict_neg.checks_failed

    # 2. Zero exit volume
    verdict_zero = gate.evaluate_exit(
        symbol="EURUSD",
        close_lots=0.0,
        open_position_volume=1.0,
    )
    assert verdict_zero.approved is False
    assert "invalid_exit_volume" in verdict_zero.checks_failed

    # 3. NaN exit volume
    verdict_nan = gate.evaluate_exit(
        symbol="EURUSD",
        close_lots=float("nan"),
        open_position_volume=1.0,
    )
    assert verdict_nan.approved is False
    assert "invalid_exit_volume" in verdict_nan.checks_failed

    # 4. Exit volume exceeds open volume
    verdict_exceeds = gate.evaluate_exit(
        symbol="EURUSD",
        close_lots=1.5,
        open_position_volume=1.0,
    )
    assert verdict_exceeds.approved is False
    assert "exit_exceeds_open_volume" in verdict_exceeds.checks_failed

    # 5. Valid bounded exit
    verdict_valid = gate.evaluate_exit(
        symbol="EURUSD",
        close_lots=0.5,
        open_position_volume=1.0,
    )
    assert verdict_valid.approved is True
    assert "bounded_exit_verified" in verdict_valid.checks_passed
