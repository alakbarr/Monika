"""Wave 14C tests closing exact residual gaps in preflight_gate, metals_donchian_trend, and outcome_evaluator."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.stages import preflight_gate as pg_mod
from monika.application.analysis.strategies import metals_donchian_trend as mdt_mod
from monika.application.analysis.strategies.base_strategy import CandleDict
from monika.application.backtest import outcome_evaluator as oe_mod


@pytest.mark.asyncio
async def test_preflight_gate_temp_mt5_disconnect_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    active_utc = datetime(2026, 8, 11, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(pg_mod.clock, "now", lambda: active_utc)
    monkeypatch.setattr(pg_mod, "get_macro_data_port", lambda _s: None)

    disc_ok = AsyncMock()
    tmp_async = SimpleNamespace(
        get_latest_tick=AsyncMock(return_value=SimpleNamespace(time=active_utc.timestamp(), spread=10.0)),
        disconnect=disc_ok,
    )
    monkeypatch.setattr(pg_mod, "create_mt5_client", lambda _cfg: tmp_async)
    ok1, _ = await pg_mod.PreFlightTurnGate.evaluate_preconditions(None, "EURUSD", settings={}, mt5_client=None)
    assert ok1 is True and disc_ok.await_count == 1

    called = {"sync": 0}

    def _sync_disc() -> None:
        called["sync"] += 1

    tmp_sync = SimpleNamespace(
        get_latest_tick=AsyncMock(return_value=SimpleNamespace(time=active_utc.timestamp(), spread=10.0)),
        disconnect=_sync_disc,
    )
    monkeypatch.setattr(pg_mod, "create_mt5_client", lambda _cfg: tmp_sync)
    ok2, _ = await pg_mod.PreFlightTurnGate.evaluate_preconditions(None, "EURUSD", settings={}, mt5_client=None)
    assert ok2 is True and called["sync"] == 1

    def _boom_disc() -> None:
        raise RuntimeError("disc fail")

    tmp_err = SimpleNamespace(
        get_latest_tick=AsyncMock(return_value=SimpleNamespace(time=active_utc.timestamp(), spread=10.0)),
        disconnect=_boom_disc,
    )
    monkeypatch.setattr(pg_mod, "create_mt5_client", lambda _cfg: tmp_err)
    ok3, _ = await pg_mod.PreFlightTurnGate.evaluate_preconditions(None, "EURUSD", settings={}, mt5_client=None)
    assert ok3 is True


def _make_d1_bars(now: datetime, *, spike_high: bool = False) -> list[CandleDict]:
    return [
        CandleDict(
            timestamp=now - timedelta(days=270 - i),
            open=2000.0 + i * 2.0,
            high=3500.0 if (spike_high and i == 50) else 2005.0 + i * 2.0,
            low=1995.0 + i * 2.0,
            close=2000.0 + i * 2.0,
            volume=100.0,
        )
        for i in range(270)
    ]


def _make_h4_bars(now: datetime, *, gap_open: bool = False) -> list[CandleDict]:
    bars = [
        CandleDict(
            timestamp=now - timedelta(hours=4 * (30 - i)),
            open=2400.0,
            high=2405.0,
            low=2395.0,
            close=2400.0,
            volume=100.0,
        )
        for i in range(29)
    ]
    if gap_open:
        bars.append(
            CandleDict(
                timestamp=now - timedelta(hours=4),
                open=2450.0,
                high=2455.0,
                low=2445.0,
                close=2450.0,
                volume=100.0,
            )
        )
    else:
        bars.append(
            CandleDict(
                timestamp=now - timedelta(hours=4),
                open=2400.0,
                high=2412.0,
                low=2399.0,
                close=2410.0,
                volume=100.0,
            )
        )
    return bars


@pytest.mark.asyncio
async def test_metals_donchian_trend_remaining_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 8, 10, 14, 0, tzinfo=timezone.utc)
    strat = mdt_mod.MetalsDonchianTrendStrategy(settings={})

    # H4 breakout gap > 0.50 * H4_ATR (39)
    ok_gap, reason_gap, _, _ = mdt_mod.check_h4_donchian_breakout(_make_h4_bars(now, gap_open=True), don_period=20)
    assert ok_gap is False and "gap" in reason_gap

    d1_spike = _make_d1_bars(now, spike_high=True)
    d1_high = _make_d1_bars(now, spike_high=False)
    h4_ok = _make_h4_bars(now, gap_open=False)

    # 52w high proximity too low (173)
    async def _candles_spike(_s: object, _sym: str, tf: str, *_a: object, **_k: object) -> list[CandleDict]:
        return h4_ok if tf == "H4" else d1_spike

    monkeypatch.setattr(strat, "get_historical_candles", _candles_spike)
    sig_prox = await strat.evaluate(None, "XAUUSD", as_of=now)
    assert sig_prox.valid is False and "52w high proximity" in sig_prox.rationale

    # Macro gate block (196)
    async def _candles_ok(_s: object, _sym: str, tf: str, *_a: object, **_k: object) -> list[CandleDict]:
        return h4_ok if tf == "H4" else d1_high

    monkeypatch.setattr(strat, "get_historical_candles", _candles_ok)
    monkeypatch.setattr(mdt_mod, "check_h4_donchian_breakout", lambda *_a, **_k: (True, "ok", 10.0, 2410.0))
    monkeypatch.setattr(mdt_mod, "evaluate_macro_intermarket_gate", AsyncMock(return_value=(False, "vix", {})))
    sig_macro = await strat.evaluate(None, "XAUUSD", as_of=now)
    assert sig_macro.valid is False and "Macro intermarket gate" in sig_macro.rationale

    # Degenerate SL/TP (205): negative SL from huge ATR
    monkeypatch.setattr(mdt_mod, "check_h4_donchian_breakout", lambda *_a, **_k: (True, "ok", 5000.0, 10.0))
    monkeypatch.setattr(mdt_mod, "evaluate_macro_intermarket_gate", AsyncMock(return_value=(True, "ok", {})))
    sig_deg = await strat.evaluate(None, "XAUUSD", as_of=now)
    assert sig_deg.valid is False and "Degenerate SL/TP" in sig_deg.rationale


@pytest.mark.asyncio
async def test_outcome_evaluator_custom_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    t0 = datetime(2026, 8, 10, 8, 0, tzinfo=timezone.utc)
    bar_mid = {
        "timestamp": t0 + timedelta(hours=1),
        "open": 2400.0,
        "high": 2405.0,
        "low": 2380.0,
        "close": 2385.0,
        "volume": 100.0,
    }
    bar_eod = {
        "timestamp": datetime(2026, 8, 10, 19, 30, tzinfo=timezone.utc),
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.5,
        "volume": 100.0,
    }

    class _Tx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_a: object) -> None:
            return None

    active_bars: list[dict[str, object]] = [bar_mid]
    port = SimpleNamespace(get_ohlcv_bars=AsyncMock(side_effect=lambda *_a, **_k: list(active_bars)))
    monkeypatch.setattr(oe_mod, "get_session", lambda: _Tx())
    monkeypatch.setattr(oe_mod, "get_backtest_data_port", lambda _s: port)

    ev = oe_mod.OutcomeEvaluator(settings={"trading": {"edge_strategy": {"strategies": {}}}})

    trade_lg = SimpleNamespace(
        symbol="XAUUSD",
        direction="buy",
        entry_price=2400.0,
        stop_loss=2390.0,
        take_profit=2440.0,
        executed_lots=0.1,
        entry_time=t0,
        source_strategy_id="london_gold_breakout",
        decision_source="edge",
        trailing_override_json=None,
    )
    res_lg = await ev.evaluate_trade(trade_lg, exit_mode=oe_mod.LONDON_GOLD_INTRADAY_MODE, apply_costs=False)
    assert res_lg["exit_reason"] == "sl_hit"

    # d1_atr_trail mode (425-437)
    bar_d1 = {
        "timestamp": t0 + timedelta(days=1),
        "open": 2400.0,
        "high": 2405.0,
        "low": 2380.0,
        "close": 2385.0,
        "volume": 100.0,
    }
    active_bars[:] = [bar_d1]
    res_d1 = await ev.evaluate_trade(trade_lg, exit_mode="d1_atr_trail", apply_costs=False)
    assert isinstance(res_d1["exit_reason"], str) and res_d1["exit_reason"]

    # equity_intraday_eod not yet due (540->440)
    trade_eq = SimpleNamespace(
        symbol="#AAPL",
        direction="buy",
        entry_price=100.0,
        stop_loss=90.0,
        take_profit=120.0,
        executed_lots=0.1,
        entry_time=datetime(2026, 8, 10, 14, 0, tzinfo=timezone.utc),
        source_strategy_id="equity_intraday_gap_fade",
        decision_source="edge",
        trailing_override_json=None,
    )
    active_bars[:] = [bar_eod]
    monkeypatch.setattr(oe_mod, "is_equity_intraday_eod_due", lambda *_a: False)
    res_eq = await ev.evaluate_trade(trade_eq, exit_mode="equity_intraday_eod", apply_costs=False)
    assert isinstance(res_eq["exit_reason"], str) and res_eq["exit_reason"] != "equity_intraday_eod"
