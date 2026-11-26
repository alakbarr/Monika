"""Tests for CORE-2 quant-edge upgrades: Connors panic-gap filters and Index IBS RSI(2)/gap filters."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.analysis.strategies.base_strategy import CandleDict
from monika.application.analysis.strategies.connors_rsi2_equity import ConnorsRsi2EquityStrategy
from monika.application.analysis.strategies.index_ibs_pullback import IndexIbsPullbackStrategy
from tests.conftest import create_mock_async_session
from tests.unit.application.analysis.strategies.test_fortress_orthogonal_strategies import _make_d1_candles

_NYSE_OPEN = datetime(2026, 11, 17, 14, 35, tzinfo=timezone.utc)


def _cfg(sid: str, **kw: object) -> dict:
    return {"trading": {"edge_strategy": {"strategies": {sid: dict(kw)}}}}


def _spx(closes: list[float] | None = None) -> list[CandleDict]:
    return _make_d1_candles(
        closes or [5000.0 + i * 2.0 for i in range(60)],
        start=datetime(2026, 8, 1, 0, 0, tzinfo=timezone.utc),
        spread=10.0,
    )


def _good_eq() -> list[CandleDict]:
    return _make_d1_candles(
        [100.0 + i * 0.5 for i in range(155)] + [180.0, 179.0, 176.0],
        start=datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc),
        spread=1.5,
    )


async def _eval_connors(strat: ConnorsRsi2EquityStrategy, spx: list[CandleDict], settings: dict | None = None):
    with patch.object(strat, "get_historical_candles", AsyncMock(side_effect=[_good_eq(), spx])):
        return await strat.evaluate(create_mock_async_session(), "#NVDA", settings=settings, as_of=_NYSE_OPEN)


@pytest.mark.asyncio
async def test_connors_spx_finite_and_rsi2_stress_filter() -> None:
    bad = [5000.0 + i * 2.0 for i in range(60)]
    bad[-3] = float("nan")
    r_nan = await _eval_connors(ConnorsRsi2EquityStrategy({}), _spx(bad))
    assert not r_nan.valid and "non-finite US500" in r_nan.rationale

    # Monotonic SPX uptrend -> RSI(2)=100 > 35: no index stress, entry blocked
    r_calm = await _eval_connors(ConnorsRsi2EquityStrategy(_cfg("connors_rsi2_equity", spx_rsi2_max=35.0)), _spx())
    assert not r_calm.valid and "US500 RSI(2)" in r_calm.rationale

    r_loose = await _eval_connors(ConnorsRsi2EquityStrategy(_cfg("connors_rsi2_equity", spx_rsi2_max=100.0)), _spx())
    assert r_loose.valid


@pytest.mark.asyncio
async def test_connors_min_atr_pct_and_atr_pct_ranking() -> None:
    r_low = await _eval_connors(ConnorsRsi2EquityStrategy(_cfg("connors_rsi2_equity", min_atr_pct=0.50)), _spx())
    assert not r_low.valid and "below" in r_low.rationale

    r_rank = await _eval_connors(ConnorsRsi2EquityStrategy(_cfg("connors_rsi2_equity", ranking_mode="atr_pct")), _spx())
    assert r_rank.valid
    assert r_rank.meta["ranking_score"] == pytest.approx(r_rank.meta["atr"] / 176.0, rel=1e-3)

    r_default = await _eval_connors(ConnorsRsi2EquityStrategy({}), _spx())
    assert r_default.meta["ranking_score"] == r_default.meta["sharpe_mom_60d"]


@pytest.mark.asyncio
async def test_connors_open_gap_filter_requires_genuine_quote_and_down_gap() -> None:
    strat = ConnorsRsi2EquityStrategy(_cfg("connors_rsi2_equity", max_open_gap_atr=-0.20))

    # No tick, no today bar, snapshot skipped (simulated clock) -> fail closed
    with patch("monika.application.analysis.strategies.connors_rsi2_equity.clock.is_simulated", return_value=True):
        r_none = await _eval_connors(strat, _spx(), settings={})
    assert not r_none.valid and "genuine open quote" in r_none.rationale

    # Flat open (gap 0 ATR) > -0.20 ATR -> rejected
    flat = {"_live_ticks": {"#NVDA": {"ask": 176.0, "bid": 175.99}}}
    r_flat = await _eval_connors(strat, _spx(), settings=flat)
    assert not r_flat.valid and "Open gap" in r_flat.rationale

    # Down-gap open (~-0.3 ATR) passes
    down = {"_live_ticks": {"#NVDA": {"ask": 175.0, "bid": 174.99}}}
    r_down = await _eval_connors(strat, _spx(), settings=down)
    assert r_down.valid and r_down.entry_price == pytest.approx(175.0)


def _index_bars() -> list[CandleDict]:
    return _make_d1_candles(
        [18000.0 + i * 10.0 for i in range(204)] + [19950.0],
        start=datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc),
        spread=40.0,
        last_high_low=(20100.0, 19940.0),
    )


def _today(open_px: float) -> CandleDict:
    return CandleDict(
        timestamp=datetime(2026, 11, 17, 14, 30, tzinfo=timezone.utc).isoformat(),
        open=open_px,
        high=open_px + 20.0,
        low=open_px - 20.0,
        close=open_px,
        volume=100.0,
    )


async def _eval_index(strat: IndexIbsPullbackStrategy, bars: list[CandleDict], symbol: str = "US100"):
    with patch.object(strat, "get_historical_candles", AsyncMock(return_value=bars)):
        return await strat.evaluate(create_mock_async_session(), symbol, as_of=_NYSE_OPEN)


@pytest.mark.asyncio
async def test_index_us30_default_and_rsi2_filter() -> None:
    assert "US30" in IndexIbsPullbackStrategy({})._effective_symbols()
    assert (await _eval_index(IndexIbsPullbackStrategy({}), _index_bars(), "US30")).valid

    r_rsi = await _eval_index(IndexIbsPullbackStrategy(_cfg("index_ibs_pullback", rsi2_max=5.0)), _index_bars())
    assert not r_rsi.valid and "RSI(2)" in r_rsi.rationale
    assert (await _eval_index(IndexIbsPullbackStrategy(_cfg("index_ibs_pullback", rsi2_max=20.0)), _index_bars())).valid


@pytest.mark.asyncio
async def test_index_open_gap_filter_fail_closed_and_signed() -> None:
    strat = IndexIbsPullbackStrategy(_cfg("index_ibs_pullback", max_open_gap_atr=0.50))
    r_none = await _eval_index(strat, _index_bars())
    assert not r_none.valid and "genuine open quote" in r_none.rationale

    assert (await _eval_index(strat, [*_index_bars(), _today(19960.0)])).valid

    strat_neg = IndexIbsPullbackStrategy(_cfg("index_ibs_pullback", max_open_gap_atr=-0.20))
    r_up = await _eval_index(strat_neg, [*_index_bars(), _today(19960.0)])
    assert not r_up.valid and "Open gap" in r_up.rationale
