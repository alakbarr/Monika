"""Regression tests for broker-offset-agnostic closed-bar causality and look-ahead elimination."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.calculators.daily_range_calculator import (
    _compute_baseline_adr,
    _is_d1_bar_forming,
    compute_daily_range_context,
)
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeStrategy
from monika.application.analysis.strategies.london_gold_breakout import LondonGoldBreakoutStrategy
from tests.conftest import create_mock_async_session


class _DummyRow:
    def __init__(self, ts: datetime, o: float, h: float, lo: float, c: float, tf: str = "D1") -> None:
        self.timestamp = ts
        self.timeframe = tf
        self.open = o
        self.high = h
        self.low = lo
        self.close = c
        self.volume = 100.0


def test_closed_before_cutoff_blocks_utc_plus_2_forming_h4_and_d1() -> None:
    """FBS UTC+2 H4 (06:00 UTC) and D1 (22:00 UTC prev day) forming bars must be excluded at 08:00 UTC."""
    ref = datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc)
    # Naive ref is normalized safely to UTC
    ref_naive = datetime(2026, 11, 17, 8, 0)
    assert EdgeStrategy._closed_before_cutoff(ref_naive, "H4", "XAUUSD") == EdgeStrategy._closed_before_cutoff(
        ref, "H4", "XAUUSD"
    )

    h4_cut = EdgeStrategy._closed_before_cutoff(ref, "H4", "XAUUSD")
    forming_h4 = datetime(2026, 11, 17, 6, 0, tzinfo=timezone.utc)
    closed_h4 = datetime(2026, 11, 17, 2, 0, tzinfo=timezone.utc)
    exact_closed_h4 = datetime(2026, 11, 17, 4, 0, tzinfo=timezone.utc)
    assert not (forming_h4 < h4_cut)
    assert closed_h4 < h4_cut
    assert exact_closed_h4 < h4_cut

    d1_cut = EdgeStrategy._closed_before_cutoff(ref, "D1", "XAUUSD")
    forming_d1_utc2 = datetime(2026, 11, 16, 22, 0, tzinfo=timezone.utc)
    closed_d1_utc2 = datetime(2026, 11, 15, 22, 0, tzinfo=timezone.utc)
    assert not (forming_d1_utc2 < d1_cut)
    assert closed_d1_utc2 < d1_cut

    # US Equity CFD D1 remains DST-safe using UTC midnight bucket
    eq_ref = datetime(2026, 11, 17, 13, 35, tzinfo=timezone.utc)
    eq_cut = EdgeStrategy._closed_before_cutoff(eq_ref, "D1", "#NVDA")
    assert eq_cut == datetime(2026, 11, 17, 0, 0, tzinfo=timezone.utc)
    assert datetime(2026, 11, 16, 14, 30, tzinfo=timezone.utc) < eq_cut

    # Unknown timeframe falls back cleanly to _current_bucket_start
    custom_cut = EdgeStrategy._closed_before_cutoff(ref, "H2", "XAUUSD")
    assert custom_cut == EdgeStrategy._current_bucket_start(ref, "H2")


@pytest.mark.asyncio
async def test_series_cache_excludes_utc_plus_2_forming_h4() -> None:
    """candle_series_cache in PIT backtests must never return forming UTC+2 H4 bars."""
    strat = LondonGoldBreakoutStrategy(settings={})
    ts_list = [
        datetime(2026, 11, 17, 2, 0, tzinfo=timezone.utc),
        datetime(2026, 11, 17, 6, 0, tzinfo=timezone.utc),  # forming at 08:00 UTC!
    ]
    candles = tuple(
        CandleDict(timestamp=t.isoformat(), open=2600.0, high=2610.0, low=2595.0, close=2605.0, volume=10.0)
        for t in ts_list
    )
    session = MagicMock()
    session.info = {"candle_series_cache": {("XAUUSD", "H4"): (ts_list, candles)}}

    res = await strat.get_historical_candles(
        session, "XAUUSD", "H4", limit=10, as_of=datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc), closed_only=True
    )
    assert len(res) == 1
    assert EdgeStrategy.parse_candle_utc(res[0]["timestamp"]) == datetime(2026, 11, 17, 2, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_daily_range_calculator_utc_plus_2_forming_d1_and_no_close_leak() -> None:
    """UTC+2 D1 bar opened at 22:00 UTC prior day must be detected as forming and never leak future close."""
    as_of = datetime(2026, 11, 17, 10, 0, tzinfo=timezone.utc)
    d1_forming_ts = datetime(2026, 11, 16, 22, 0, tzinfo=timezone.utc)
    assert _is_d1_bar_forming(d1_forming_ts, as_of) is True
    assert _is_d1_bar_forming(datetime(2026, 11, 15, 22, 0, tzinfo=timezone.utc), as_of) is False

    # Forming D1 bar has huge fake future close 2700 (range 100), while H1 bars up to 09:00 UTC only moved 10
    d1_rows = [_DummyRow(d1_forming_ts, 2600.0, 2700.0, 2600.0, 2695.0, "D1")] + [
        _DummyRow(d1_forming_ts - timedelta(days=i), 2600.0, 2650.0, 2600.0, 2625.0, "D1") for i in range(1, 12)
    ]
    h1_rows = [
        _DummyRow(datetime(2026, 11, 16, 23, 0, tzinfo=timezone.utc), 2600.0, 2605.0, 2599.0, 2604.0, "H1"),
        _DummyRow(datetime(2026, 11, 17, 9, 0, tzinfo=timezone.utc), 2604.0, 2609.0, 2603.0, 2608.0, "H1"),
    ]

    def _exec_side_effect(stmt):
        res = MagicMock()
        q_str = str(stmt)
        if "H1" in q_str or "timestamp >=" in q_str:
            res.scalars().all.return_value = h1_rows
        else:
            res.scalars().all.return_value = d1_rows
        return res

    mock_session = create_mock_async_session()
    mock_session.execute = AsyncMock(side_effect=_exec_side_effect)

    ctx = await compute_daily_range_context(mock_session, "XAUUSD", {}, as_of=as_of)
    assert ctx["adr"] == pytest.approx(50.0)
    assert ctx["today_range_so_far"] == pytest.approx(10.0)
    assert ctx["room_remaining_pct"] == pytest.approx(0.80)

    # Baseline ADR excludes forming D1 bar cleanly without double-dropping
    base_adr = await _compute_baseline_adr(mock_session, "XAUUSD", 10, as_of=as_of)
    assert base_adr == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_london_gold_breakout_strict_utc_asian_window_and_insufficient_asia_bars() -> None:
    """Real dated candles with fewer than 3 Asian H1 bars (01-05 UTC) must fail closed."""
    strat = LondonGoldBreakoutStrategy(settings={})
    session = create_mock_async_session()
    as_of = datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc)

    # 28 prior-day bars + only 1 bar from today (07:00 UTC, zero 01-05 UTC Asian bars)
    candles = [
        CandleDict(
            timestamp=(datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc) + timedelta(hours=i)).isoformat(),
            open=2600.0,
            high=2605.0,
            low=2595.0,
            close=2601.0,
            volume=100.0,
        )
        for i in range(28)
    ]
    candles.append(
        CandleDict(
            timestamp=datetime(2026, 11, 17, 7, 0, tzinfo=timezone.utc).isoformat(),
            open=2600.0,
            high=2620.0,
            low=2599.0,
            close=2618.0,
            volume=200.0,
        )
    )
    d1_bars = [
        CandleDict(
            timestamp=(datetime(2026, 10, 25, 0, 0, tzinfo=timezone.utc) + timedelta(days=i)).isoformat(),
            open=2600.0,
            high=2630.0,
            low=2570.0,
            close=2600.0,
            volume=1000.0,
        )
        for i in range(20)
    ]

    async def _get_bars(*_args, timeframe="H1", **_kw):
        return d1_bars if str(timeframe).upper() == "D1" else candles

    with patch.object(strat, "get_historical_candles", side_effect=_get_bars):
        sig = await strat.evaluate(session, "XAUUSD", as_of=as_of)
    assert sig.valid is False
    assert "insufficient_asia_bars" in sig.tags


@pytest.mark.asyncio
async def test_london_gold_breakout_uses_today_utc_asia_bars_when_present() -> None:
    """When >=3 today UTC Asian H1 bars (01-05 UTC) exist, breakout uses that exact session range."""
    strat = LondonGoldBreakoutStrategy(settings={})
    session = create_mock_async_session()
    as_of = datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc)

    candles = [
        CandleDict(
            timestamp=(datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc) + timedelta(hours=i)).isoformat(),
            open=2600.0,
            high=2606.0,
            low=2594.0,
            close=2601.0,
            volume=100.0,
        )
        for i in range(25)
    ]
    for h in (1, 2, 3, 4, 5):
        candles.append(
            CandleDict(
                timestamp=datetime(2026, 11, 17, h, 0, tzinfo=timezone.utc).isoformat(),
                open=2600.0,
                high=2605.0,
                low=2598.0,
                close=2602.0,
                volume=100.0,
            )
        )
    candles.append(
        CandleDict(
            timestamp=datetime(2026, 11, 17, 7, 0, tzinfo=timezone.utc).isoformat(),
            open=2603.0,
            high=2614.0,
            low=2602.0,
            close=2612.0,
            volume=200.0,
        )
    )
    d1_bars = [
        CandleDict(
            timestamp=(datetime(2026, 10, 25, 0, 0, tzinfo=timezone.utc) + timedelta(days=i)).isoformat(),
            open=2600.0,
            high=2630.0,
            low=2570.0,
            close=2600.0,
            volume=1000.0,
        )
        for i in range(20)
    ]

    async def _get_bars2(*_args, timeframe="H1", **_kw):
        return d1_bars if str(timeframe).upper() == "D1" else candles

    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    dxy_rows = [{"date": (as_of - timedelta(days=i)).isoformat(), "close": 100.0} for i in range(55)]
    fake_macro = SimpleNamespace(get_latest_dxy=AsyncMock(return_value=dxy_rows))
    with (
        patch.object(strat, "get_historical_candles", side_effect=_get_bars2),
        patch(
            "monika.application.analysis.strategies.london_gold_breakout.get_macro_data_port",
            return_value=fake_macro,
        ),
    ):
        sig = await strat.evaluate(session, "XAUUSD", as_of=as_of)
    assert sig.valid is True
    assert sig.direction == "buy"
    assert sig.meta["asian_high"] == pytest.approx(2605.0)
    assert sig.meta["asian_low"] == pytest.approx(2598.0)


@pytest.mark.asyncio
async def test_daily_range_auto_fetch_h4_atr_with_prev_close() -> None:
    """_auto_fetch_h4_atr computes true range using previous H4 close when available."""
    from monika.application.analysis.calculators.daily_range_calculator import _auto_fetch_h4_atr

    h4_bars = [
        {"timeframe": "H4", "high": 2620.0, "low": 2610.0, "close": 2615.0},
        {"timeframe": "H4", "high": 2612.0, "low": 2600.0, "close": 2602.0},
    ]
    fake_repo = MagicMock()
    fake_repo.get_latest_indicator = AsyncMock(return_value=None)
    fake_repo.get_ohlcv_bars_window = AsyncMock(return_value=h4_bars)
    with patch(
        "monika.application.analysis.calculators.daily_range_calculator.get_analysis_data_port",
        return_value=fake_repo,
    ):
        atr = await _auto_fetch_h4_atr(
            create_mock_async_session(), "XAUUSD", datetime(2026, 11, 17, 10, 0, tzinfo=timezone.utc), []
        )
    assert atr == pytest.approx(18.0)
