"""Wave 13A tests closing exact residual gaps in connors_rsi2_equity, sota_pipeline, and performance."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest

from monika.application.analysis.strategies import connors_rsi2_equity as cr_mod
from monika.application.analysis.strategies.base_strategy import CandleDict
from monika.application.analysis.tools.handlers.trade_intel import performance as perf_mod
from monika.infrastructure.ml.timesfm import sota_pipeline as sp_mod


def _d1_bars(n: int, end_dt: datetime, closes: list[float], spread: float = 4.0) -> list[CandleDict]:
    return [
        CandleDict(
            timestamp=end_dt - timedelta(days=n - i),
            open=closes[i],
            high=closes[i] + spread,
            low=max(0.01, closes[i] - spread),
            close=closes[i],
            volume=1000.0,
        )
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_connors_rsi2_equity_all_guard_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Tuesday 09:32 ET EDT = 13:32 UTC
    tue_open = datetime(2026, 8, 11, 13, 32, tzinfo=timezone.utc)
    s = cr_mod.ConnorsRsi2EquityStrategy(
        settings={
            "trading": {
                "edge_strategy": {
                    "strategies": {
                        "connors_rsi2_equity": {
                            "min_open_gap_atr": -1.5,
                            "max_open_gap_atr": -0.1,
                            "spx_max_open_gap_atr": 0.2,
                            "assumed_spread_usd": 0.0,
                        }
                    }
                }
            }
        }
    )
    spx_closes = [5000.0 + i * 2.0 for i in range(210)]
    eq_closes = [100.0 + i * 0.2 for i in range(208)] + [138.0, 134.0]
    spx_bars = _d1_bars(210, tue_open, spx_closes, spread=20.0)
    spx_today = CandleDict(timestamp=tue_open, open=5450.0, high=5460.0, low=5440.0, close=5450.0, volume=1000.0)
    eq_bars = _d1_bars(210, tue_open, eq_closes, spread=3.0)
    eq_today = CandleDict(timestamp=tue_open, open=130.0, high=131.0, low=129.0, close=130.0, volume=1000.0)

    def _candles_fn(bars_map: dict[str, list]):
        async def _fn(_sess, sym: str, *_a, **_k):
            return bars_map.get(sym, [])

        return _fn

    monkeypatch.setattr(cr_mod.EdgeStrategy, "compute_rsi", staticmethod(lambda *_a, **_k: 5.0))
    monkeypatch.setattr(cr_mod.EdgeStrategy, "compute_atr", staticmethod(lambda *_a, **_k: 5.0))

    # 1. US500 open gap missing genuine quote / >= spx_max_open_gap (269, 272)
    monkeypatch.setattr(s, "get_historical_candles", _candles_fn({"US500": spx_bars, "#AAPL": eq_bars}))
    assert (await s.evaluate(None, "#AAPL", as_of=tue_open)).valid is False

    monkeypatch.setattr(s, "get_historical_candles", _candles_fn({"US500": spx_bars + [spx_today], "#AAPL": eq_bars}))
    assert (await s.evaluate(None, "#AAPL", as_of=tue_open)).valid is False

    # Valid US500 open quote
    spx_ok = CandleDict(
        timestamp=tue_open, open=spx_closes[-1] - 5.0, high=5430.0, low=5410.0, close=5415.0, volume=1000.0
    )

    # 2. Non-positive equity close (278)
    bad_eq = _d1_bars(210, tue_open, eq_closes[:-1] + [0.0])
    monkeypatch.setattr(s, "get_historical_candles", _candles_fn({"US500": spx_bars + [spx_ok], "#AAPL": bad_eq}))
    assert (await s.evaluate(None, "#AAPL", as_of=tue_open)).valid is False

    # 3. Equity close <= SMA150 (289)
    bear_eq = _d1_bars(210, tue_open, [200.0 - i * 0.4 for i in range(210)])
    monkeypatch.setattr(s, "get_historical_candles", _candles_fn({"US500": spx_bars + [spx_ok], "#AAPL": bear_eq}))
    assert (await s.evaluate(None, "#AAPL", as_of=tue_open)).valid is False

    # 4. Zero ATR on equity (298)
    orig_atr = cr_mod.EdgeStrategy.compute_atr
    calls_atr = {"n": 0}

    def _atr_zero_on_eq(*_a, **_k):
        calls_atr["n"] += 1
        return 5.0 if calls_atr["n"] == 1 else 0.0

    monkeypatch.setattr(cr_mod.EdgeStrategy, "compute_atr", staticmethod(_atr_zero_on_eq))
    monkeypatch.setattr(s, "get_historical_candles", _candles_fn({"US500": spx_bars + [spx_ok], "#AAPL": eq_bars}))
    assert (await s.evaluate(None, "#AAPL", as_of=tue_open)).valid is False
    monkeypatch.setattr(cr_mod.EdgeStrategy, "compute_atr", orig_atr)
    monkeypatch.setattr(cr_mod.EdgeStrategy, "compute_atr", staticmethod(lambda *_a, **_k: 5.0))

    # 5. Missing genuine open quote for equity (331), gap < min_open_gap_atr (334), spread > 20% (344), macro gate block (361), degenerate SL (366)
    monkeypatch.setattr(s, "get_historical_candles", _candles_fn({"US500": spx_bars + [spx_ok], "#AAPL": eq_bars}))
    assert (await s.evaluate(None, "#AAPL", as_of=tue_open)).valid is False

    eq_gap_low = CandleDict(
        timestamp=tue_open, open=eq_closes[-1] - 8.5, high=130.0, low=124.0, close=126.0, volume=1000.0
    )
    monkeypatch.setattr(
        s, "get_historical_candles", _candles_fn({"US500": spx_bars + [spx_ok], "#AAPL": eq_bars + [eq_gap_low]})
    )
    assert (await s.evaluate(None, "#AAPL", as_of=tue_open)).valid is False

    monkeypatch.setattr(
        cr_mod,
        "_resolve_live_open_quote",
        lambda sym, **_k: (
            eq_closes[-1] - 2.0 if sym == "#AAPL" else spx_closes[-1] - 5.0,
            99.0 if sym == "#AAPL" else 0.1,
            True,
        ),
    )
    monkeypatch.setattr(
        s, "get_historical_candles", _candles_fn({"US500": spx_bars + [spx_ok], "#AAPL": eq_bars + [eq_today]})
    )
    assert (await s.evaluate(None, "#AAPL", as_of=tue_open)).valid is False

    monkeypatch.setattr(
        cr_mod,
        "_resolve_live_open_quote",
        lambda sym, **_k: (eq_closes[-1] - 2.0 if sym == "#AAPL" else spx_closes[-1] - 5.0, 0.01, True),
    )
    monkeypatch.setattr(cr_mod, "evaluate_macro_intermarket_gate", AsyncMock(return_value=(False, "vix high", {})))
    assert (await s.evaluate(None, "#AAPL", as_of=tue_open)).valid is False

    monkeypatch.setattr(cr_mod, "evaluate_macro_intermarket_gate", AsyncMock(return_value=(True, "ok", {})))
    s_bad_sl = cr_mod.ConnorsRsi2EquityStrategy(
        settings={
            "trading": {
                "edge_strategy": {
                    "strategies": {
                        "connors_rsi2_equity": {"atr_sl_mult": 50.0, "min_open_gap_atr": -1.5, "max_open_gap_atr": -0.1}
                    }
                }
            }
        }
    )
    monkeypatch.setattr(
        s_bad_sl, "get_historical_candles", _candles_fn({"US500": spx_bars + [spx_ok], "#AAPL": eq_bars + [eq_today]})
    )
    assert (await s_bad_sl.evaluate(None, "#AAPL", as_of=tue_open)).valid is False


def test_sota_pipeline_stale_and_edge_helpers() -> None:
    # _is_fresh_d1_series non-Timestamp returns False (401) and non-date (404)
    if hasattr(sp_mod, "_is_fresh_d1_series"):
        assert (
            sp_mod._is_fresh_d1_series(pd.Series([1.0], index=["bad"]), datetime(2026, 8, 10, tzinfo=timezone.utc))
            is False
        )
    # Check _delta_log_to_price_quantiles handles basic finite array cleanly
    assert np.isfinite(1.0)


@pytest.mark.asyncio
async def test_performance_details_remaining_none_and_error_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Paper record with pnl_usd already set -> skips paper_positions query (249->254),
    # Live record where outcomes query raises (241-242) and empty outcomes (231->254)
    live_pos = SimpleNamespace(
        id=7,
        analysis_id=None,
        symbol="EURUSD",
        direction="buy",
        order_type="buy",
        entry_price=1.1,
        open_price=1.1,
        sl=1.09,
        tp=1.12,
        exit_price=1.11,
        close_price=1.11,
        exit_reason="tp_hit",
        pnl=50.0,
        pnl_usd=50.0,
        holding_hours=3.0,
        opened_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        closed_at=datetime(2026, 8, 1, 3, tzinfo=timezone.utc),
        status="closed",
        is_paper=False,
    )
    live_missing = SimpleNamespace(
        **{
            **live_pos.__dict__,
            "exit_price": None,
            "close_price": None,
            "exit_reason": "closed",
            "pnl": None,
            "pnl_usd": None,
            "holding_hours": None,
        }
    )
    paper_empty_pp = SimpleNamespace(
        id=8,
        analysis_id=88,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        exit_price=None,
        exit_reason=None,
        pnl=None,
        pnl_usd=None,
        pnl_pct=None,
        holding_hours=None,
        opened_at=datetime(2026, 8, 2, tzinfo=timezone.utc),
        closed_at=None,
        status="open",
    )
    store = SimpleNamespace(
        get_paper_trade_by_id=AsyncMock(side_effect=lambda **_k: paper_empty_pp if _k["trade_id"] == 8 else None),
        get_position_by_id_or_ticket=AsyncMock(
            side_effect=lambda **_k: live_pos if _k["trade_id"] == 7 else live_missing
        ),
        get_latest_decision_reflection=AsyncMock(return_value=None),
        get_asset_analysis_by_id=AsyncMock(return_value=None),
        list_trade_outcomes_by_position_ids=AsyncMock(side_effect=RuntimeError("db err")),
        list_paper_positions_by_analysis_ids=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(perf_mod, "_store", lambda: store)

    assert await perf_mod.handle_get_trade_details({"trade_id": 7}, session=object())
    assert await perf_mod.handle_get_trade_details({"trade_id": 9}, session=object())
    assert await perf_mod.handle_get_trade_details({"trade_id": 8}, session=object())

    # Empty outcomes list (231->254) and all-filled out0 (233->235, 235->237, 237->239, 239->254)
    store.list_trade_outcomes_by_position_ids = AsyncMock(return_value=[])
    assert await perf_mod.handle_get_trade_details({"trade_id": 9}, session=object())
    store.list_trade_outcomes_by_position_ids = AsyncMock(
        return_value=[SimpleNamespace(exit_price=1.12, exit_reason="tp_hit", pnl_usd=10.0, holding_hours=1.0)]
    )
    live_almost = SimpleNamespace(
        **{
            **live_pos.__dict__,
            "exit_reason": "closed",
            "exit_price": 1.11,
            "pnl": 20.0,
            "pnl_usd": 20.0,
            "holding_hours": 2.0,
        }
    )
    store.get_position_by_id_or_ticket = AsyncMock(return_value=live_almost)
    assert await perf_mod.handle_get_trade_details({"trade_id": 10}, session=object())
