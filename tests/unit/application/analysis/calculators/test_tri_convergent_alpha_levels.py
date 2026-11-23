import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.analysis.calculators.intraday_level_optimizer import compute_optimal_levels
from monika.application.analysis.strategies.tri_convergent_alpha import TriConvergentAlphaStrategy
from monika.infrastructure.database.models import PriceOHLCV, TechnicalIndicator


async def _seed_bullish_xauusd_h1_candles(db_session, as_of: datetime, n_bars: int = 70) -> None:
    """Seed closed H1 OHLCV bars producing a positive Alpha Zoo composite score (> 0.35)."""
    bars: list[PriceOHLCV] = []
    for i in range(n_bars - 1):
        close = 2600.0 + i * 1.1
        open_px = close - 0.5
        bars.append(
            PriceOHLCV(
                symbol="XAUUSD",
                timeframe="H1",
                timestamp=as_of - timedelta(hours=n_bars - i),
                open=open_px,
                high=close + 0.8,
                low=open_px - 0.5,
                close=close,
                volume=1000.0,
            )
        )

    prev_close = 2600.0 + (n_bars - 2) * 1.1
    open_last = prev_close - 2.0
    close_last = prev_close + 0.05
    bars.append(
        PriceOHLCV(
            symbol="XAUUSD",
            timeframe="H1",
            timestamp=as_of - timedelta(hours=1),
            open=open_last,
            high=close_last + 6.0,
            low=open_last - 1.0,
            close=close_last,
            volume=5000.0,
        )
    )
    db_session.add_all(bars)
    await db_session.commit()


@pytest.mark.asyncio
async def test_intraday_level_optimizer_harmonization_and_aliases(caplog, db_session):
    """Verify that compute_optimal_levels sets sl_ceiling_harmonized, provides backward-compatible

    aliases (stop_loss, take_profit, rr_ratio), and logs at DEBUG instead of INFO.
    """
    as_of = datetime(2026, 10, 7, 13, 0, tzinfo=timezone.utc)
    # Derived values matching the real-world XAUUSD scenario:
    # raw_min_sl = 36.25651 * 1.1 = 39.88216
    # sl_max = 45.32064 (< 39.88216 * 1.15 = 45.86448)
    db_session.add(
        TechnicalIndicator(
            symbol="XAUUSD",
            timeframe="H4",
            indicator_name="ATR_14",
            timestamp=as_of - timedelta(hours=1),
            value_json='{"atr": 36.25651}',
        )
    )
    await db_session.commit()

    with (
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
                session=db_session,
                symbol="XAUUSD",
                direction="buy",
                entry_price=2700.0,
                settings=settings,
                as_of=as_of,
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
async def test_tri_convergent_alpha_adopts_optimal_levels_without_fallback(db_session):
    """Verify that TriConvergentAlphaStrategy successfully consumes optimal_levels

    (via both standard and alias keys) without falling back to naive ATR multipliers.
    """
    strategy = TriConvergentAlphaStrategy()
    as_of = datetime(2026, 10, 7, 13, 0, tzinfo=timezone.utc)
    await _seed_bullish_xauusd_h1_candles(db_session, as_of)

    with (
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
            session=db_session,
            symbol="XAUUSD",
            settings={},
            as_of=as_of,
        )

        assert signal.valid is True
        assert signal.direction == "buy"
        # Crucial: prove it adopted the SMC level optimizer values, NOT the 1.5x fallback!
        assert signal.stop_loss == prescribed_sl
        assert signal.take_profit == prescribed_tp


@pytest.mark.asyncio
async def test_tri_convergent_alpha_rejects_when_level_optimizer_disallows_entry(db_session):
    """Verify that TriConvergentAlphaStrategy returns an invalid signal when

    compute_optimal_levels disallows entry (e.g. insufficient room within ADR).
    """
    strategy = TriConvergentAlphaStrategy()
    as_of = datetime(2026, 10, 7, 13, 0, tzinfo=timezone.utc)
    await _seed_bullish_xauusd_h1_candles(db_session, as_of)

    with (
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
            session=db_session,
            symbol="XAUUSD",
            settings={},
            as_of=as_of,
        )

        assert signal.valid is False
        assert signal.direction is None
        assert "insufficient_rr_within_adr" in signal.rationale
