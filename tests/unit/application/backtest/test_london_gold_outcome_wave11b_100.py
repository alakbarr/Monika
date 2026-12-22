"""Wave 11B tests closing edge coverage gaps in _london_gold_outcome.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from monika.application.backtest import _london_gold_outcome as lgo


def test_london_gold_outcome_sell_and_max_hold_branches() -> None:
    calls: list[tuple] = []

    class _Eval:
        def _calculate_outcome(self, trade, ts, px, reason, **_kw):
            calls.append((reason, px))
            return {"reason": reason, "px": px, "ts": ts}

    ev = _Eval()
    t0 = datetime(2026, 8, 3, 14, 0, tzinfo=timezone.utc)
    prior = [
        SimpleNamespace(timestamp=t0 - timedelta(days=20 - i), open=100.0, high=102.0, low=98.0, close=100.0)
        for i in range(15)
    ]

    # Sell side SL hit (182-185)
    sell_trade = SimpleNamespace(direction="sell", stop_loss=105.0, take_profit=90.0, entry_price=100.0)
    bar_sl = SimpleNamespace(timestamp=t0 + timedelta(days=1), open=100.0, high=106.0, low=99.0, close=104.0)
    res_sl = lgo.evaluate_d1_atr_trail_bars(
        ev,
        trade=sell_trade,
        bars=[bar_sl],
        prior_bars=prior,
        trade_entry_time=t0,
        spread_pip=0.2,
        apply_costs=False,
        atr_pips=None,
        strats_cfg={},
        strat_id="metals_donchian_trend",
    )
    assert res_sl is not None and res_sl["reason"] == "sl_hit"

    # Sell side trailing + max_hold_trading_days expiry (202->212, 222-243)
    bars_hold = [
        SimpleNamespace(
            timestamp=t0 + timedelta(days=i),
            open=99.0 - i * 0.2,
            high=100.0 - i * 0.2,
            low=98.0 - i * 0.2,
            close=99.0 - i * 0.2,
        )
        for i in range(1, 5)
    ]
    res_hold = lgo.evaluate_d1_atr_trail_bars(
        ev,
        trade=SimpleNamespace(direction="sell", stop_loss=115.0, take_profit=50.0, entry_price=100.0),
        bars=bars_hold,
        prior_bars=prior,
        trade_entry_time=t0,
        spread_pip=0.0,
        apply_costs=False,
        atr_pips=None,
        strats_cfg={"metals_donchian_trend": {"max_hold_trading_days": 2, "trail_mult": 1.0}},
        strat_id="metals_donchian_trend",
    )
    assert res_hold is not None and res_hold["reason"] == "d1_atr_trail_max_hold"

    # Buy side trailing + return None when neither SL/TP/hold hit (235-238, 243)
    bars_buy = [
        SimpleNamespace(
            timestamp=t0 + timedelta(days=i),
            open=100.0 + i * 0.5,
            high=102.0 + i * 0.5,
            low=99.5 + i * 0.5,
            close=101.0 + i * 0.5,
        )
        for i in range(1, 3)
    ]
    res_none = lgo.evaluate_d1_atr_trail_bars(
        ev,
        trade=SimpleNamespace(direction="buy", stop_loss=80.0, take_profit=150.0, entry_price=100.0),
        bars=bars_buy,
        prior_bars=prior,
        trade_entry_time=t0,
        spread_pip=0.0,
        apply_costs=False,
        atr_pips=None,
        strats_cfg={"crypto_asymmetric_trend": {"max_hold_calendar_days": 45, "trail_mult": 1.0}},
        strat_id="crypto_asymmetric_trend",
    )
    assert res_none is None

    # step_equity_sma5_d1_bar with profit_lock_atr_mult=0 (269->282)
    from zoneinfo import ZoneInfo

    ny_tz = ZoneInfo("America/New_York")
    sl_out, days_out, rsn_out = lgo.step_equity_sma5_d1_bar(
        bar=SimpleNamespace(high=105.0, low=99.0, close=104.0),
        bar_dt=t0 + timedelta(days=1),
        trade=SimpleNamespace(entry_price=100.0),
        trade_entry_time=t0,
        is_buy=True,
        cur_sl=95.0,
        eq_closes=[100.0, 100.0, 100.0, 100.0],
        eq_days_held=0,
        open_ny_date=t0.astimezone(ny_tz).date(),
        ny_tz=ny_tz,
        profit_lock_atr_mult=0.0,
        entry_atr_s1=0.0,
        max_hold_days=10,
    )
    assert sl_out == 95.0 and days_out == 1 and rsn_out == "equity_sma5_d1"
