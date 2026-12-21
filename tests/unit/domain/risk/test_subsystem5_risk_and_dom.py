import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone
from monika.domain.risk.risk_gate import RiskGate, SizingResult
from monika.infrastructure.brokers.mt5.client import _calculate_dom_vwap


def test_dom_ladder_walk_vwap():
    # Mock book items: BookItem(type, price, volume, volume_dbl)
    # Official MT5 API: BOOK_TYPE_SELL = 1 (Asks walked for BUY), BOOK_TYPE_BUY = 2 (Bids walked for SELL)
    mock_item1 = MagicMock(type=1, price=1.1000, volume_dbl=2.0)
    mock_item2 = MagicMock(type=1, price=1.1005, volume_dbl=3.0)
    mock_item3 = MagicMock(type=1, price=1.1010, volume_dbl=5.0)

    mock_info = MagicMock(point=0.0001, digits=4)

    import sys
    from types import SimpleNamespace

    fake_mt5 = SimpleNamespace(
        market_book_get=lambda _sym: [mock_item1, mock_item2, mock_item3],
        symbol_info=lambda _sym: mock_info,
    )
    with patch.dict(sys.modules, {"MetaTrader5": fake_mt5}):
        # Test 1: Order for 4.0 lots BUY
        # Takes 2.0 @ 1.1000 and 2.0 @ 1.1005
        # VWAP = (2*1.1000 + 2*1.1005) / 4 = 1.10025
        res = _calculate_dom_vwap("EURUSD", "buy", 4.0)

        assert res["has_dom"] is True
        assert res["bbo_price"] == 1.1000
        assert res["filled_pct"] == 1.0
        # Expected VWAP ~ 1.1003 (rounded to 4 digits)
        assert abs(res["vwap"] - 1.10025) < 1e-4
        # Slippage: |1.10025 - 1.1000| / 0.0001 = 2.5 pts
        assert abs(res["slippage_pts"] - 2.5) < 0.2


@pytest.mark.asyncio
async def test_risk_gate_adv_liquidity_floor():
    settings = {"trading": {"risk": {}}}
    rg = RiskGate(settings)

    session = MagicMock()
    # Mock ADV query returning 20 days with 500 volume -> ADV = 500
    mock_execute = AsyncMock()
    mock_scalar_result = MagicMock()
    mock_scalar_result.scalars.return_value.all.return_value = [500.0] * 20
    mock_execute.return_value = mock_scalar_result
    session.execute = mock_execute

    # 1. Order of 10 lots > 1% of 500 (5.0 lots) -> Must be rejected
    sizing_excessive = SizingResult(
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
        raw_lots=10.0,
        recommended_lots=10.0,
        rr_ratio=2.0,
        is_valid=True,
    )
    ok, reason = await rg._check_adv_liquidity(
        session, "EURUSD", sizing_excessive, as_of=datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc)
    )
    assert ok is False
    assert "exceeds 1.0% of 20-day ADV" in reason

    # 2. Order of 1.0 lots <= 1% of 500 (5.0 lots) -> Approved
    sizing_ok = SizingResult(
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
        raw_lots=1.0,
        recommended_lots=1.0,
        rr_ratio=2.0,
        is_valid=True,
    )
    ok_pass, msg = await rg._check_adv_liquidity(
        session, "EURUSD", sizing_ok, as_of=datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc)
    )
    assert ok_pass is True


@pytest.mark.asyncio
async def test_risk_gate_adv_liquidity_fail_closed_on_error():
    """Verify ADV liquidity check fails closed on database exception in operational mode."""
    settings = {"trading": {"risk": {}}}
    rg = RiskGate(settings)

    session = MagicMock()
    session.execute.side_effect = RuntimeError("Database connection lost")

    sizing = SizingResult(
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
        raw_lots=1.0,
        recommended_lots=1.0,
        rr_ratio=2.0,
        is_valid=True,
    )

    ok, reason = await rg._check_adv_liquidity(
        session, "EURUSD", sizing, as_of=datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), is_backtest=False
    )
    assert ok is False
    assert "fail-closed" in reason


@pytest.mark.asyncio
async def test_risk_gate_rejects_nan_lots_and_prices():
    """Verify NaN values in sizing, prices, or lots are rejected fail-closed."""
    settings = {"trading": {"risk": {}}}
    rg = RiskGate(settings)

    nan_sizing = SizingResult(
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
        raw_lots=float("nan"),
        recommended_lots=float("nan"),
        rr_ratio=2.0,
        is_valid=True,
    )

    ok_valid, msg_valid = await rg._check_sizing_valid(nan_sizing)
    assert ok_valid is False
    assert "non-finite" in msg_valid

    ok_lot, msg_lot = await rg._check_lot_size(nan_sizing)
    assert ok_lot is False
    assert "non-finite" in msg_lot


@pytest.mark.asyncio
async def test_risk_gate_evidence_gate():
    settings = {"trading": {"risk": {}}}
    rg = RiskGate(settings)
    session = MagicMock()

    # Mock AssetAnalysis with strategy_id and regime
    mock_analysis = MagicMock()
    mock_analysis.strategy_id = "failing_alpha"
    mock_analysis.market_regime = "ranging"

    with patch(
        "monika.application.analysis.strategies.evidence_store.EvidenceStore.validate_strategy_for_trade",
        return_value=(False, "Negative expectancy -0.22"),
    ):
        ok, reason = await rg._check_evidence_gate(session, "EURUSD", analysis=mock_analysis)
        assert ok is False
        assert "Negative expectancy" in reason

    with patch(
        "monika.application.analysis.strategies.evidence_store.EvidenceStore.validate_strategy_for_trade",
        return_value=(True, "Approved"),
    ):
        ok, reason = await rg._check_evidence_gate(session, "EURUSD", analysis=mock_analysis)
        assert ok is True
