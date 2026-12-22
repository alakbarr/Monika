"""Regression tests for real bugs fixed in index_ibs_pullback, _paper_d1_atr_exit, paper_fill_evaluator, and mt5_live_adapter."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.strategies.index_ibs_pullback import IndexIbsPullbackStrategy
from monika.application.analytics import _paper_d1_atr_exit as pda
from monika.application.analytics.paper_fill_evaluator import LONDON_GOLD_INTRADAY_MODE, PaperFillEvaluator
from monika.infrastructure.brokers import mt5_live_adapter as mla


@pytest.mark.asyncio
async def test_index_ibs_pullback_rejects_nan_rsi2_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    strat = IndexIbsPullbackStrategy(
        settings={"strategies": {"index_ibs_pullback": {"enabled": True, "rsi2_max": 20.0}}}
    )
    from monika.application.analysis.strategies.base_strategy import CandleDict

    now = datetime(2026, 8, 10, 13, 35, tzinfo=timezone.utc)  # Mon 09:35 ET
    bars = [
        CandleDict(
            timestamp=now - timedelta(days=i + 1),
            open=500.0,
            high=505.0,
            low=495.0,
            close=500.0,
            volume=1000.0,
        )
        for i in range(210, -1, -1)
    ]
    bars[-2]["close"] = 502.0
    bars[-1]["close"] = 501.0  # > SMA200 (~500) and < prev2_close (502)
    bars[-1]["low"] = 500.8
    bars[-1]["high"] = 505.0  # IBS = (501 - 500.8) / 4.2 = 0.048
    monkeypatch.setattr(strat, "get_historical_candles", AsyncMock(return_value=bars))
    monkeypatch.setattr(strat, "compute_rsi", lambda *_a, **_k: float("nan"))
    sig = await strat.evaluate(None, "US500", as_of=now)
    assert sig.valid is False and "RSI(2)" in sig.rationale


@pytest.mark.asyncio
async def test_paper_d1_atr_exit_passes_datetime_and_is_causal() -> None:
    base = datetime(2026, 7, 1, tzinfo=timezone.utc)
    bars_a = [
        SimpleNamespace(
            timestamp=base + timedelta(days=i),
            open=100.0 + i,
            high=102.0 + i,
            low=99.0 + i,
            close=101.0 + i,
        )
        for i in range(5)
    ]
    bars_b = [SimpleNamespace(**vars(b)) for b in bars_a]
    bars_b[-1].high = 500.0  # extreme future spike must not alter earlier trail SL!
    bars_b[-1].low = 1.0

    trailed_a: list[float] = []
    trailed_b: list[float] = []
    seen_ts: list[object] = []

    async def _finalize(ts, px, reason):
        seen_ts.append(ts)
        return {"exit_time": ts, "exit_price": px, "exit_reason": reason}

    trade_a = SimpleNamespace(direction="buy", opened_at=base, stop_loss=90.0, take_profit=None, symbol="AAPL")
    trade_b = SimpleNamespace(direction="buy", opened_at=base, stop_loss=90.0, take_profit=None, symbol="AAPL")
    ev_a = SimpleNamespace(_bars_since_open=AsyncMock(return_value=bars_a))
    ev_b = SimpleNamespace(_bars_since_open=AsyncMock(return_value=bars_b))

    res_a, mod_a = await pda.apply_d1_atr_trail_paper_exit(
        evaluator=ev_a,
        session=None,
        trade=trade_a,
        override_cfg={"trail_mult": 1.0, "max_hold_calendar_days": 2},
        now=base + timedelta(days=10),
        spread=0.0,
        trail_fn=lambda _t, sl: (trailed_a.append(sl), True)[1],
        finalize_bar_close=_finalize,
    )
    res_b, mod_b = await pda.apply_d1_atr_trail_paper_exit(
        evaluator=ev_b,
        session=None,
        trade=trade_b,
        override_cfg={"trail_mult": 1.0, "max_hold_calendar_days": 2},
        now=base + timedelta(days=10),
        spread=0.0,
        trail_fn=lambda _t, sl: (trailed_b.append(sl), True)[1],
        finalize_bar_close=_finalize,
    )
    assert isinstance(seen_ts[0], datetime)
    assert res_a is not None and res_b is not None
    assert mod_a == mod_b
    assert trailed_a == trailed_b


@pytest.mark.asyncio
async def test_paper_fill_evaluator_handles_none_stop_loss_in_london_gold() -> None:
    base = datetime(2026, 8, 10, 10, 0, tzinfo=timezone.utc)
    bar = SimpleNamespace(timestamp=base + timedelta(hours=1), open=2500.0, high=2510.0, low=2490.0, close=2505.0)
    ev = PaperFillEvaluator(settings={})
    ev._bars_since_open = AsyncMock(return_value=[bar])
    ev._resolve_init_sl = AsyncMock(return_value=None)
    ev._spread = lambda _sym: 0.2
    for direction in ("buy", "sell"):
        trade = SimpleNamespace(
            symbol="XAUUSD",
            direction=direction,
            opened_at=base,
            entry_price=2500.0,
            stop_loss=None,
            take_profit=None,
            initial_risk_pct=1.0,
            risk_pct=1.0,
        )
        res, sl_mod = await ev.apply_custom_mode_paper_bar_exit(
            None, trade, {"mode": LONDON_GOLD_INTRADAY_MODE, "max_hold_hours": 14.0}, base + timedelta(hours=2)
        )
        assert res is None and sl_mod is False


@pytest.mark.asyncio
async def test_mt5_live_adapter_preserves_expiration_utc_from_order_object() -> None:
    exp_dt = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
    fake_mt5 = SimpleNamespace(place_order=AsyncMock(return_value={"success": True, "ticket": 2001}))
    adapter = mla.MT5LiveAdapter(mt5_client=fake_mt5)
    o_place = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        requested_volume=0.1,
        requested_price=1.1000,
        order_type="limit",
        client_order_id="c_exp2",
        expiration_utc=exp_dt,
    )
    await adapter.submit_order(order=o_place, sl=1.09, tp=1.11)
    assert fake_mt5.place_order.call_args.kwargs.get("expiration_utc") == exp_dt
