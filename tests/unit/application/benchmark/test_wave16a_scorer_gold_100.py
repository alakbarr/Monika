"""Wave 16A tests closing exact residual gaps in decision_model_scorer.py and london_gold_breakout.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.strategies import london_gold_breakout as lgb_mod
from monika.application.benchmark import decision_model_scorer as dms_mod


def test_decision_model_scorer_noul_none_meta_skip_and_no_cal_reqs() -> None:
    # Covers decision_model_scorer.py: 103->105 (_noul_probs non-finite -> None),
    # 211 (skip meta/notes/_confidence_min/_tolerance), 228 (empty pairs -> 10.0)
    assert (
        dms_mod._resolve_output_confidence(
            {"_noul_probs": {"q1": "not-a-float"}, "q1_confidence": 0.75},
            "q1",
        )
        == 0.75
    )
    assert dms_mod._calibration_pairs({"a": 1}, {"meta": {"x": 1}, "notes": "n", "a_tolerance": 0.1}) == []
    assert dms_mod._score_calibration({"a": 1}, {"meta": {"x": 1}, "notes": "n"}) == 10.0


@pytest.mark.asyncio
async def test_london_gold_breakout_d1_cutoff_invalid_atr_and_invalid_ohlc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers london_gold_breakout.py: 59->56 (D1 bar >= cutoff skipped),
    # 141 (invalid/zero ATR -> invalid_atr), 187 (non-finite candle OHLC -> invalid_ohlc)
    strat = lgb_mod.LondonGoldBreakoutStrategy(settings={})
    utc_now = datetime(2026, 8, 10, 8, 0, tzinfo=timezone.utc)
    # 1 bar >= cutoff skipped (59->56) plus <16 valid closed bars
    d1_bars = [{"timestamp": utc_now + timedelta(days=1), "close": 2400.0}]
    strat.get_historical_candles = AsyncMock(return_value=d1_bars)
    ok, atr_pct, _msg = await strat._check_causal_d1_regime(SimpleNamespace(), "XAUUSD", utc_now)
    assert ok is False and atr_pct == 0.0

    # Mock regime gate OK so evaluate reaches ATR and OHLC checks
    strat._check_causal_d1_regime = AsyncMock(return_value=(True, 0.01, "ok"))

    # Case 1: invalid ATR (<= 0) hits 141
    bars_zero_atr = [
        {
            "timestamp": utc_now - timedelta(hours=20 - i),
            "open": 2400.0,
            "high": 2400.0,
            "low": 2400.0,
            "close": 2400.0,
        }
        for i in range(25)
    ]
    strat.get_historical_candles = AsyncMock(return_value=bars_zero_atr)
    sig1 = await strat.evaluate(SimpleNamespace(), "XAUUSD", as_of=utc_now)
    assert sig1.valid is False and "invalid_atr" in (sig1.tags or [])

    # Case 2: valid ATR and >=3 today Asian H1 bars (01:00..05:59 UTC), non-finite curr open hits 187
    bars_nan = [
        {
            "timestamp": datetime(2026, 8, 9, 7, 0, tzinfo=timezone.utc) + timedelta(hours=i),
            "open": 2400.0,
            "high": 2410.0,
            "low": 2390.0,
            "close": 2402.0,
        }
        for i in range(25)
    ]
    bars_nan[-1]["open"] = float("nan")
    # Ensure at least 3 bars fall in 2026-08-10 01:00..05:59 UTC
    strat.get_historical_candles = AsyncMock(return_value=bars_nan)
    sig2 = await strat.evaluate(SimpleNamespace(), "XAUUSD", as_of=utc_now)
    assert sig2.valid is False and "invalid_ohlc" in (sig2.tags or [])
