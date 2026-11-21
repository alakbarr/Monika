import logging
from unittest.mock import AsyncMock, patch

import numpy as np
import pandas as pd
import pytest

from monika.application.analysis.calculators.intraday_level_optimizer import compute_optimal_levels
from monika.application.analysis.strategies.tri_convergent_alpha import TriConvergentAlphaStrategy


@pytest.mark.asyncio
async def test_intraday_level_optimizer_harmonization_and_aliases(caplog):
    """Verify that compute_optimal_levels sets sl_ceiling_harmonized, provides backward-compatible

    aliases (stop_loss, take_profit, rr_ratio), and logs at DEBUG instead of INFO.
    """
    mock_session = AsyncMock()

    # Derived values matching the real-world XAUUSD scenario:
    # raw_min_sl = 36.25651 * 1.1 = 39.88216
    # sl_max = 45.32064 (< 39.88216 * 1.15 = 45.86448)
    with (
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer._get_atr",
            return_value=36.25651,
        ),
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer.compute_daily_range_context",
            return_value={
                "adr": 129.48,
                "target_tp_min_distance": 50.0,
                "target_tp_max_distance": 100.0,
                "target_sl_max_distance": 45.32064,
                "entry_allowed": True,
                "volatility_regime": "normal",
            },
        ),
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer._collect_zones",
            return_value=[],
        ),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new_callable=AsyncMock,
            return_value={},
        ),
    ):
        settings = {
            "trading": {
                "risk": {
                    "min_sl_atr_multiplier_by_symbol": {"XAUUSD": 1.1},
                    "min_rr_ratio": 1.5,
                }
            }
        }
        with caplog.at_level(logging.DEBUG, logger="TradingAgent.IntradayLevelOptimizer"):
            caplog.clear()
            res = await compute_optimal_levels(
                session=mock_session,
                symbol="XAUUSD",
                direction="buy",
                entry_price=2700.0,
                settings=settings,
            )

        # 1. Verify harmonization flag
        assert res.get("sl_ceiling_harmonized") is True, "Expected sl_ceiling_harmonized to be True"

        # 2. Verify dual-key aliases
        assert res.get("stop_loss") == res.get("sl")
        assert res.get("take_profit") == res.get("tp1")
        assert res.get("rr_ratio") == res.get("selected_rr")
        assert res.get("stop_loss") is not None
        assert res.get("take_profit") is not None

        # 3. Verify logging level: No INFO log, but DEBUG log contains harmonization text
        info_logs = [
            record
            for record in caplog.records
            if record.levelno == logging.INFO and "Harmonizing SL ceiling" in record.message
        ]
        assert len(info_logs) == 0, f"Expected 0 INFO logs for harmonization, found: {info_logs}"

        debug_logs = [
            record
            for record in caplog.records
            if record.levelno == logging.DEBUG and "Harmonizing SL ceiling" in record.message
        ]
        assert len(debug_logs) == 1, f"Expected 1 DEBUG log for harmonization, found: {debug_logs}"


@pytest.mark.asyncio
async def test_tri_convergent_alpha_adopts_optimal_levels_without_fallback():
    """Verify that TriConvergentAlphaStrategy successfully consumes optimal_levels

    (via both standard and alias keys) without falling back to naive ATR multipliers.
    """
    strategy = TriConvergentAlphaStrategy()

    # Synthesize candles that produce a bullish composite factor conviction
    n_bars = 70
    trend = np.linspace(2600.0, 2680.0, n_bars)
    candles = [
        {
            "open": float(trend[i] - 0.5),
            "high": float(trend[i] + 2.0),
            "low": float(trend[i] - 1.0),
            "close": float(trend[i] + 1.0),
            "volume": 2000.0 + i * 50.0,
        }
        for i in range(n_bars)
    ]

    mock_session = AsyncMock()

    with (
        patch.object(
            strategy,
            "get_historical_candles",
            new_callable=AsyncMock,
            return_value=candles,
        ),
        patch.object(
            strategy,
            "_compute_zoo_alpha_score",
            return_value=(0.55, {"alpha_vw_mom": 0.8}),
        ),
        patch(
            "monika.application.analysis.strategies.tri_convergent_alpha.get_timesfm_engine",
        ) as mock_get_tfm,
        patch(
            "monika.application.analysis.strategies.tri_convergent_alpha.compute_optimal_levels",
            new_callable=AsyncMock,
        ) as mock_opt,
    ):
        mock_tfm = mock_get_tfm.return_value.return_value
        mock_tfm.get_latest_forecast = AsyncMock(return_value=None)

        # Mock optimal levels with specific SMC prices
        prescribed_entry = 2681.0
        prescribed_sl = 2640.0
        prescribed_tp = 2760.0
        prescribed_rr = round((prescribed_tp - prescribed_entry) / (prescribed_entry - prescribed_sl), 2)

        mock_opt.return_value = {
            "symbol": "XAUUSD",
            "direction": "buy",
            "entry_price": prescribed_entry,
            "sl": prescribed_sl,
            "tp1": prescribed_tp,
            "selected_rr": prescribed_rr,
            "stop_loss": prescribed_sl,
            "take_profit": prescribed_tp,
            "rr_ratio": prescribed_rr,
            "entry_allowed": True,
        }

        signal = await strategy.evaluate(
            session=mock_session,
            symbol="XAUUSD",
            settings={},
        )

        assert signal.valid is True
        assert signal.direction == "buy"
        # Crucial: prove it adopted the SMC level optimizer values, NOT the 1.5x fallback!
        assert signal.stop_loss == prescribed_sl
        assert signal.take_profit == prescribed_tp


@pytest.mark.asyncio
async def test_tri_convergent_alpha_rejects_when_level_optimizer_disallows_entry():
    """Verify that TriConvergentAlphaStrategy returns an invalid signal when

    compute_optimal_levels disallows entry (e.g. insufficient room within ADR).
    """
    strategy = TriConvergentAlphaStrategy()

    n_bars = 70
    trend = np.linspace(2600.0, 2680.0, n_bars)
    candles = [
        {
            "open": float(trend[i] - 0.5),
            "high": float(trend[i] + 2.0),
            "low": float(trend[i] - 1.0),
            "close": float(trend[i] + 1.0),
            "volume": 2000.0 + i * 50.0,
        }
        for i in range(n_bars)
    ]

    mock_session = AsyncMock()

    with (
        patch.object(
            strategy,
            "get_historical_candles",
            new_callable=AsyncMock,
            return_value=candles,
        ),
        patch.object(
            strategy,
            "_compute_zoo_alpha_score",
            return_value=(0.55, {"alpha_vw_mom": 0.8}),
        ),
        patch(
            "monika.application.analysis.strategies.tri_convergent_alpha.get_timesfm_engine",
        ) as mock_get_tfm,
        patch(
            "monika.application.analysis.strategies.tri_convergent_alpha.compute_optimal_levels",
            new_callable=AsyncMock,
        ) as mock_opt,
    ):
        mock_tfm = mock_get_tfm.return_value.return_value
        mock_tfm.get_latest_forecast = AsyncMock(return_value=None)

        mock_opt.return_value = {
            "symbol": "XAUUSD",
            "direction": "buy",
            "entry_price": 2681.0,
            "sl": 2640.0,
            "tp1": 2760.0,
            "selected_rr": 1.9,
            "entry_allowed": False,
            "rejection_reason": "insufficient_rr_within_adr",
        }

        signal = await strategy.evaluate(
            session=mock_session,
            symbol="XAUUSD",
            settings={},
        )

        assert signal.valid is False
        assert signal.direction is None
        assert "insufficient_rr_within_adr" in signal.rationale
