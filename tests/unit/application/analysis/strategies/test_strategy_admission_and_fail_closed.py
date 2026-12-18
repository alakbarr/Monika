"""Regression tests for Wave 1 Strategy Admission, DecayMonitor, PretradeGate & SignalArbitrator fail-closed invariants."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator
from monika.application.analysis.strategies.base_strategy import EdgeSignal, StrategyTier
from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor
from monika.application.analysis.strategies.pretrade_gate import (
    PRETRADE_PROFILE_POLICIES,
    evaluate_pretrade_gate,
)
from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner


def test_decay_monitor_unknown_strategy_fails_closed():
    """Unknown / unmonitored non-validated strategy must return False (fail-closed)."""
    mon = StrategyDecayMonitor()
    assert mon.is_tradeable("unknown_unregistered_strategy_xyz") is False


def test_decay_monitor_unloaded_db_blocks_non_validated_strategy():
    """Before load_from_db(), non-validated strategy without explicit health record fails closed."""
    mon = StrategyDecayMonitor()
    assert mon._db_loaded is False
    assert mon.is_tradeable("experimental_unvalidated_strat") is False


@pytest.mark.asyncio
async def test_decay_monitor_peek_health_does_not_mutate_and_db_failure_blocks_validated():
    """Repeated is_tradeable()+peek_health() never flips unmonitored to True; DB failure blocks VALIDATED."""
    mon = StrategyDecayMonitor()
    assert mon.is_tradeable("experimental_unvalidated_strat") is False
    assert mon.peek_health("experimental_unvalidated_strat") is None
    assert mon.is_tradeable("experimental_unvalidated_strat") is False

    bad_session = MagicMock()
    bad_session.execute = AsyncMock(side_effect=RuntimeError("db_down"))
    await mon.load_from_db(bad_session)
    assert mon._db_load_failed is True
    assert mon.is_tradeable("asia_brk_metals") is False


@pytest.mark.asyncio
async def test_edge_strategy_runner_blocks_experimental_in_live_mode_run_once():
    """EXPERIMENTAL non-alpha strategy must be blocked in live mode at run_once admission."""
    settings = {
        "trading": {
            "asset_universe": ["XAUUSD"],
            "paper_trading": {"enabled": False},
        }
    }
    runner = EdgeStrategyRunner(settings=settings)
    sig = EdgeSignal(
        strategy_id="london_gold_breakout",
        symbol="XAUUSD",
        direction="buy",
        valid=True,
        confidence=0.85,
        entry_price=2650.0,
        stop_loss=2635.0,
        take_profit=2680.0,
    )

    added_rows: list[object] = []
    mock_session = MagicMock()
    mock_res = MagicMock()
    mock_res.all.return_value = []
    mock_res.scalar_one_or_none.return_value = None
    mock_session.execute = AsyncMock(return_value=mock_res)
    mock_session.add = MagicMock(side_effect=added_rows.append)

    routed_calls: list[dict] = []

    class _RecordingReactiveGraph:
        async def ainvoke(self, state, config=None):
            routed_calls.append(state)
            return state

    with (
        patch(
            "monika.application.scheduler.edge_strategy_runner.validate_data_freshness",
            AsyncMock(return_value={"ready": True}),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            AsyncMock(return_value={"regime": "trend"}),
        ),
        patch(
            "monika.application.scheduler.edge_strategy_runner.StrategyRegistry.evaluate_all",
            AsyncMock(return_value=[sig]),
        ),
        patch(
            "monika.application.scheduler.edge_strategy_runner.StrategyRegistry.get_tier",
            return_value=StrategyTier.EXPERIMENTAL,
        ),
        patch("monika.application.scheduler.edge_strategy_runner.get_session") as mock_get_session,
        patch(
            "monika.application.graph.reactive_graph.get_reactive_graph",
            return_value=_RecordingReactiveGraph(),
        ),
    ):
        mock_get_session.return_value.__aenter__.return_value = mock_session
        await runner.run_once()
        assert routed_calls == []
        assert added_rows == []
        assert runner._signal_cooldowns == {}


@pytest.mark.asyncio
async def test_pretrade_gate_does_not_blanket_bypass_core_profiles():
    """Core pretrade profiles must use explicit policies and still run chop/microstructure checks."""
    assert "london_gold_brk" in PRETRADE_PROFILE_POLICIES
    assert "metals_m15_brk" in PRETRADE_PROFILE_POLICIES
    assert "metals_h4_don20" in PRETRADE_PROFILE_POLICIES
    assert "equity_d1_mr" in PRETRADE_PROFILE_POLICIES

    sig = EdgeSignal(
        strategy_id="london_gold_breakout",
        symbol="XAUUSD",
        direction="buy",
        valid=True,
        confidence=0.85,
        entry_price=2650.0,
        stop_loss=2635.0,
        take_profit=2680.0,
        factor_family="breakout",
        meta={"pretrade_profile": "london_gold_brk"},
    )
    mock_session = MagicMock()
    mock_res = MagicMock()
    mock_res.scalars.return_value.all.return_value = []
    mock_session.execute = AsyncMock(return_value=mock_res)

    with (
        patch(
            "monika.application.analysis.strategies.pretrade_gate.compute_bollinger_donchian_chop",
            AsyncMock(return_value={"chop_block": True, "reason": "severe_chop"}),
        ),
        patch(
            "monika.application.analysis.strategies.pretrade_gate.compute_volume_profile",
            AsyncMock(return_value={"regime": "imbalanced"}),
        ),
        patch(
            "monika.application.analysis.strategies.pretrade_gate.classify_market_regime",
            AsyncMock(return_value={"adx": 28.0}),
        ),
    ):
        allowed, reason = await evaluate_pretrade_gate(
            mock_session,
            "XAUUSD",
            {},
            strategy_type="breakout",
            signal=sig,
            as_of=datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc),
        )
        assert allowed is False
        assert "chop_block" in reason


@pytest.mark.asyncio
async def test_signal_arbitrator_fails_closed_on_zero_entry_and_sl():
    """Actionable buy/sell with entry<=0 and sl<=0 must fail closed to avoid."""
    arb = SignalArbitrator(settings={})
    mock_session = None
    llm_dec = {
        "decision": "buy",
        "confidence": 0.85,
        "entry_price": 0.0,
        "stop_loss": 0.0,
        "take_profit": 1.1200,
    }
    res = await arb.arbitrate(
        mock_session,
        "EURUSD",
        quant_signal=None,
        llm_decision=llm_dec,
        regime_info={"regime": "trend"},
    )
    assert res.decision == "avoid"
    assert res.selected_source == "fail_closed_geometry_violation"


@pytest.mark.asyncio
async def test_signal_arbitrator_unifies_volatile_chop_for_london_gold_brk():
    """Volatile chop must block london_gold_brk consistently across all branches."""
    arb = SignalArbitrator(settings={})
    sig = {
        "strategy_id": "london_gold_breakout",
        "direction": "buy",
        "valid": True,
        "confidence": 0.85,
        "entry_price": 2650.0,
        "stop_loss": 2635.0,
        "take_profit": 2680.0,
        "meta": {"pretrade_profile": "london_gold_brk"},
    }
    res = await arb.arbitrate(
        None,
        "XAUUSD",
        quant_signal=sig,
        llm_decision={"decision": "wait", "confidence": 0.5},
        regime_info={"regime": "volatile_chop", "volatility_chop": {"chop_block": True}},
    )
    assert res.decision == "avoid"
    assert res.selected_source == "chop_block_suppression"
