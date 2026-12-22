"""Unit tests closing edge, NYSE hold-expiry, sell D1 ATR trail, and partial exit branches."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.scheduler import _trailing_stop_exit_helpers as tsh


@pytest.mark.asyncio
async def test_timesfm_dyn_exit_and_d1_atr_trail_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    now_utc = datetime(2026, 8, 12, 16, 0, tzinfo=timezone.utc)
    pos = SimpleNamespace(
        id=1,
        symbol="AAPL",
        direction="buy",
        entry_price=100.0,
        sl=95.0,
        volume=1.0,
        mt5_ticket=12345,
        is_paper=False,
        source_strategy_id="connors_rsi2_equity",
        opened_at=datetime(2026, 8, 7, 14, 0, tzinfo=timezone.utc),
    )
    store = SimpleNamespace(
        get_timesfm_volatility_forecast=AsyncMock(
            return_value={
                "is_fallback": False,
                "volatility_expansion_ratio": 0.70,
                "quantiles": {f"q{d}": [101.0] * 5 for d in range(10, 100, 10)},
            }
        ),
        list_recent_ohlcv_bars=AsyncMock(return_value=[]),
    )
    mgr = SimpleNamespace(
        settings={"timesfm": {"dynamic_exit": {"enabled": True, "profit_arm_r": 0.25}}},
        execution_service=SimpleNamespace(close_position_by_ticket=AsyncMock(return_value={"success": True})),
        _close_position_with_paper_sync=AsyncMock(return_value=True),
    )
    monkeypatch.setattr(tsh, "resolve_risk_distance", AsyncMock(return_value=5.0))

    # Unknown instrument spec -> returns (True, None, "", None)
    monkeypatch.setattr(tsh, "get_instrument_spec", lambda _sym: None)
    res_nospec = await tsh.eval_equity_sma5_d1(mgr, None, store, pos, ["AAPL"], {}, 103.0, 100.0, 95.0, 2.0, now_utc)
    assert res_nospec == (True, None, "", None)

    # Low profit_r branch -> skips forecast lookup
    res_low = await tsh.eval_equity_sma5_d1(mgr, None, store, pos, ["AAPL"], {}, 100.2, 100.0, 95.0, 2.0, now_utc)
    assert res_low == (True, None, "", None)

    # Fallback forecast -> skips partial exit
    store_fb = SimpleNamespace(
        list_recent_ohlcv_bars=AsyncMock(return_value=[]),
        get_timesfm_volatility_forecast=AsyncMock(return_value={"is_fallback": True}),
    )
    assert await tsh.eval_equity_sma5_d1(mgr, None, store_fb, pos, ["AAPL"], {}, 103.0, 100.0, 95.0, 2.0, now_utc) == (
        True,
        None,
        "",
        None,
    )

    # High vol ratio & high excursion ratio -> skips partial exit
    store_hi = SimpleNamespace(
        list_recent_ohlcv_bars=AsyncMock(return_value=[]),
        get_timesfm_volatility_forecast=AsyncMock(
            return_value={
                "is_fallback": False,
                "volatility_expansion_ratio": 1.5,
                "quantiles": {f"q{d}": [120.0] * 5 for d in range(10, 100, 10)},
            }
        ),
    )
    assert await tsh.eval_equity_sma5_d1(mgr, None, store_hi, pos, ["AAPL"], {}, 103.0, 100.0, 95.0, 2.0, now_utc) == (
        True,
        None,
        "",
        None,
    )

    # _count_nyse_business_days_elapsed
    assert tsh._count_nyse_business_days_elapsed(now_utc, now_utc) == 0
    assert (
        tsh._count_nyse_business_days_elapsed(
            datetime(2026, 8, 7, 14, 0, tzinfo=timezone.utc),  # Friday
            datetime(2026, 8, 12, 14, 0, tzinfo=timezone.utc),  # Wednesday (Mon, Tue, Wed = 3)
        )
        == 3
    )

    # eval_d1_atr_trail: calendar days expiry
    res_cal = await tsh.eval_d1_atr_trail(
        mgr, None, store, pos, ["AAPL"], {"max_hold_calendar_days": 3}, 103.0, 100.0, 95.0, 2.0, now_utc
    )
    assert res_cal[0] is False or res_cal[3] is not None

    # eval_d1_atr_trail: trading days expiry
    res_td = await tsh.eval_d1_atr_trail(
        mgr, None, store, pos, ["AAPL"], {"max_hold_trading_days": 2}, 103.0, 100.0, 95.0, 2.0, now_utc
    )
    assert res_td[0] is False or res_td[3] is not None

    # eval_d1_atr_trail: <15 closed D1 bars (plus non-datetime & today bars skipped)
    short_bars = [
        SimpleNamespace(timestamp="bad", high=102.0, low=98.0, close=100.0),
        SimpleNamespace(timestamp=now_utc, high=102.0, low=98.0, close=100.0),
    ]
    store_short = SimpleNamespace(list_recent_ohlcv_bars=AsyncMock(return_value=short_bars))
    assert await tsh.eval_d1_atr_trail(mgr, None, store_short, pos, ["AAPL"], {}, 103.0, 100.0, 95.0, 2.0, now_utc) == (
        True,
        None,
        "",
        None,
    )

    # eval_d1_atr_trail: 20 bars before opened_at -> no held_bars
    old_bars = [
        SimpleNamespace(
            timestamp=datetime(2026, 7, d, 0, 0, tzinfo=timezone.utc),
            high=102.0,
            low=98.0,
            close=100.0,
        )
        for d in range(25, 5, -1)
    ]
    store_old = SimpleNamespace(list_recent_ohlcv_bars=AsyncMock(return_value=old_bars))
    assert await tsh.eval_d1_atr_trail(mgr, None, store_old, pos, ["AAPL"], {}, 103.0, 100.0, 95.0, 0.0, now_utc) == (
        True,
        None,
        "",
        None,
    )

    # eval_d1_atr_trail: sell side tightening SL using computed D1 ATR (atr=0.0)
    sell_bars = [
        SimpleNamespace(
            timestamp=datetime(2026, 8, d, 0, 0, tzinfo=timezone.utc)
            if d <= 11
            else datetime(2026, 7, 30, 0, 0, tzinfo=timezone.utc),
            high=105.0,
            low=99.0,
            close=101.0,
        )
        for d in range(11, -10, -1)
        if d >= 1
    ] + [
        SimpleNamespace(
            timestamp=datetime(2026, 7, d, 0, 0, tzinfo=timezone.utc),
            high=105.0,
            low=99.0,
            close=101.0,
        )
        for d in range(30, 15, -1)
    ]
    pos_sell = SimpleNamespace(
        id=2,
        symbol="AAPL",
        direction="sell",
        entry_price=105.0,
        sl=120.0,
        volume=1.0,
        opened_at=datetime(2026, 8, 7, 14, 0, tzinfo=timezone.utc),
    )
    store_sell = SimpleNamespace(list_recent_ohlcv_bars=AsyncMock(return_value=sell_bars))
    res_sell = await tsh.eval_d1_atr_trail(
        mgr, None, store_sell, pos_sell, ["AAPL"], {"trail_mult": 1.0}, 100.0, 105.0, 120.0, 0.0, now_utc
    )
    assert res_sell[0] is True and res_sell[1] is not None and res_sell[1] < 120.0

    # Sell side with current_sl already tighter and positive atr -> returns None
    res_sell_no = await tsh.eval_d1_atr_trail(
        mgr, None, store_sell, pos_sell, ["AAPL"], {"trail_mult": 1.0}, 100.0, 105.0, 101.0, 2.0, now_utc
    )
    assert res_sell_no == (True, None, "", None)
