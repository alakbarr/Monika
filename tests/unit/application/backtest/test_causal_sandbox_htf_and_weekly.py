"""Tests for O(1) causal sandbox, causal HTF indicators, OutcomeEvaluator friction multiplier, and weekly consistency."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import math
import runpy
from types import SimpleNamespace

from hypothesis import given, settings as hyp_settings, strategies as st
import numpy as np
import pandas as pd
import pytest

from monika.application.backtest.indicator_catalog import CATALOG_BY_ID, resolve_indicator_series_key
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.visual_strategy_compiler import compute_causal_indicator_matrix
from monika.application.backtest.weekly_consistency import (
    _one_sided_p_value,
    compute_weekly_and_robustness_metrics,
)
from monika.application.scheduler._user_strategy_worker import (
    _build_safe_globals,
    _enrich_bar,
    _make_causal_view,
    _normalize_signal,
    _validate_ast_in_worker,
    main as worker_main,
    run_worker_payload,
)


def _sample_bars(n: int = 6) -> list[dict[str, object]]:
    base = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
    hours = [2, 9, 15, 21, 22, 23]
    minutes = [0, 0, 0, 56, 10, 30]
    bars: list[dict[str, object]] = []
    for i in range(n):
        ts = base.replace(hour=hours[i % len(hours)], minute=minutes[i % len(minutes)]) + timedelta(days=i // 6)
        bars.append(
            {
                "timestamp": ts.isoformat().replace("+00:00", "Z"),
                "open": 100.0 + i,
                "high": 101.0 + i,
                "low": 99.0 + i,
                "close": 100.5 + i,
            }
        )
    return bars


def test_causal_view_operations_and_o1_cursor() -> None:
    seq = (10, 20, 30, 40, 50)
    cursor = [3]
    view = _make_causal_view(seq, cursor)

    assert len(view) == 3
    assert view[0] == 10
    assert view[-1] == 30
    assert view[1:5] == (20, 30)
    assert view[::-1] == (30, 20, 10)
    assert list(view) == [10, 20, 30]
    assert repr(view) == "_CausalView(len=3)"

    with pytest.raises(IndexError):
        _ = view[3]
    with pytest.raises(IndexError):
        _ = view[-4]
    with pytest.raises(AttributeError):
        _ = view.advance

    cursor[0] = 5
    assert len(view) == 5
    assert view[-1] == 50


def test_sandbox_security_attacks_blocked() -> None:
    attacks = [
        "import os\ndef evaluate(b, i): return None",
        "from . import helper\ndef evaluate(b, i): return None",
        "def evaluate(b, i): return eval('1+1')",
        "def evaluate(b, i): return b._seq",
        "def evaluate(b, i): return (x for x in b)",
        "async def evaluate(b, i): return None",
        "def evaluate(b, i):\n  global x\n  return None",
        "def evaluate(b, i): return b.gi_frame",
        "def evaluate(b, i): return getattr(b, '__len__')",
    ]
    for code in attacks:
        with pytest.raises(ValueError):
            _validate_ast_in_worker(code)

    # Attack 10: runtime .advance() on causal view raises AttributeError
    bars = _sample_bars(4)
    res = run_worker_payload(
        {
            "code": (
                "def evaluate(bars, ind):\n"
                "  try:\n"
                "    bars.advance()\n"
                "  except Exception:\n"
                "    return 'buy'\n"
                "  return None\n"
            ),
            "bars": bars,
            "indicators": {"close": [100.5, 101.5, 102.5, 103.5]},
            "start_index": 1,
        }
    )
    assert res["ok"] is True
    assert len(res["signals"]) == 3

    # Attack 11: runtime mutation of bar dict or numpy array fails
    env = _build_safe_globals()
    arr = env["np"].zeros(3)
    with pytest.raises(ValueError):
        arr[0] = 1.0
    with pytest.raises(ImportError):
        env["__builtins__"]["__import__"]("os")
    with pytest.raises(ImportError):
        env["__builtins__"]["__import__"]("math", level=1)
    assert env["__builtins__"]["__import__"]("math").sqrt(4) == 2.0
    assert env["__builtins__"]["__import__"]("numpy").__name__ == "numpy"
    assert env["__builtins__"]["__import__"]("statistics").mean([1, 2, 3]) == 2.0
    assert env["np"].array([1.0, 2.0]).tolist() == [1.0, 2.0]
    assert env["np"].mean([1.0, 3.0]) == 2.0
    assert dir(env["np"]) == []
    with pytest.raises(AttributeError):
        _ = env["np"].nonexistent_attr
    with pytest.raises(AttributeError):
        env["np"]._private = 1

    # Valid imports + non-forbidden call (len)
    valid_res = run_worker_payload(
        {
            "code": "import math\nfrom math import sqrt\ndef evaluate(b, i): return {'direction': 'buy', 'confidence': 0.8} if len(b) > 1 and sqrt(4) == 2 else None",
            "bars": bars,
            "indicators": {"close": [100.5, 101.5, 102.5, 103.5]},
            "start_index": 1,
        }
    )
    assert valid_res["ok"] is True
    assert len(valid_res["signals"]) == 3


def test_bar_enrichment_sessions_and_immutability() -> None:
    bars = _sample_bars(6)
    orig_copy = [dict(b) for b in bars]
    enriched = [_enrich_bar(b) for b in bars]
    assert bars == orig_copy  # Input not mutated

    sessions = [b["session"] for b in enriched]
    assert sessions == ["asia", "london", "ny", "rollover", "rollover", "off_peak"]
    assert enriched[0]["utc_hour"] == 2
    assert isinstance(enriched[0]["weekday"], int)

    naive = _enrich_bar({"timestamp": "2026-01-05T10:00:00", "close": 1.0})
    assert naive["session"] == "london"
    bad_ts = _enrich_bar({"timestamp": "not-a-date", "close": 1.0})
    assert "session" not in bad_ts
    no_ts = _enrich_bar({"close": 1.0})
    assert "session" not in no_ts


def test_worker_normalize_signal_and_main_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _normalize_signal(None, 0) is None
    assert _normalize_signal("buy", 1)["direction"] == "buy"
    assert _normalize_signal("short", 2)["direction"] == "sell"
    assert _normalize_signal("hold", 3) is None
    assert _normalize_signal(123, 4) is None
    assert _normalize_signal({"direction": "long", "confidence": "bad", "stop_loss": True}, 5)["confidence"] == 0.65
    assert _normalize_signal({"direction": "short", "confidence": 0.9}, 6)["direction"] == "sell"
    assert _normalize_signal({"direction": "invalid"}, 6) is None

    with pytest.raises(ValueError):
        run_worker_payload({"code": "x = 1", "bars": _sample_bars(2)})

    payload = {
        "code": "def evaluate(bars, ind): return 'buy' if bars[-1]['session'] == 'london' else None",
        "bars": _sample_bars(3),
        "indicators": {"close": [1.0, 2.0, 3.0]},
        "start_index": 1,
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    out_buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", out_buf)
    assert worker_main() == 0
    parsed = json.loads(out_buf.getvalue())
    assert parsed["ok"] is True
    assert len(parsed["signals"]) == 1

    monkeypatch.setattr("sys.stdin", io.StringIO("{bad json"))
    err_buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", err_buf)
    assert worker_main() == 1
    assert json.loads(err_buf.getvalue())["ok"] is False

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr("sys.stdout", io.StringIO())
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("monika.application.scheduler._user_strategy_worker", run_name="__main__")
    assert exc_info.value.code == 0


def test_causal_htf_indicators_zero_leak_across_weekend_gap() -> None:
    for key in ("htf_ema_50", "htf_ema_200", "htf_adx_14", "htf_atr_14"):
        assert key in CATALOG_BY_ID
        assert resolve_indicator_series_key(key) == key

    # Build 300 H1 bars skipping weekends (Sat/Sun) so HTF EMA50/ADX14/ATR14 warm up cleanly
    timestamps: list[datetime] = []
    cur = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
    while len(timestamps) < 300:
        if cur.weekday() < 5:
            timestamps.append(cur)
        cur += timedelta(hours=1)

    idx = pd.DatetimeIndex(timestamps)
    base_close = np.linspace(100.0, 130.0, len(idx)) + np.sin(np.arange(len(idx)) * 0.2)
    df = pd.DataFrame(
        {
            "open": base_close - 0.2,
            "high": base_close + 0.6,
            "low": base_close - 0.6,
            "close": base_close,
            "volume": np.full(len(idx), 100.0),
        },
        index=idx,
    )

    mat_orig = compute_causal_indicator_matrix(df, symbol="EURUSD", timeframe="H1")
    assert all(k in mat_orig for k in ("htf_ema_50", "htf_ema_200", "htf_adx_14", "htf_atr_14"))
    assert mat_orig["htf_ema_50"][0] is None  # Before first 4h bar closes

    # Perturb bars inside an active 4h window [2026-01-20 12:00 .. 15:00] and all subsequent bars
    cutoff = datetime(2026, 1, 20, 12, 0, tzinfo=timezone.utc)
    cutoff_pos = idx.get_loc(cutoff)
    df_pert = df.copy()
    df_pert.iloc[cutoff_pos:, df_pert.columns.get_loc("close")] += 50.0
    df_pert.iloc[cutoff_pos:, df_pert.columns.get_loc("high")] += 50.0

    mat_pert = compute_causal_indicator_matrix(df_pert, symbol="EURUSD", timeframe="H1")
    # At 12:00..15:00 (4 bars inside [12:00, 16:00)), HTF values MUST NOT leak future 16:00 close!
    for key in ("htf_ema_50", "htf_ema_200", "htf_adx_14", "htf_atr_14"):
        assert mat_orig[key][: cutoff_pos + 4] == mat_pert[key][: cutoff_pos + 4]


def test_outcome_evaluator_friction_multiplier() -> None:
    with pytest.raises(ValueError):
        OutcomeEvaluator(friction_multiplier=-0.5)
    with pytest.raises(ValueError):
        OutcomeEvaluator(friction_multiplier=float("nan"))
    with pytest.raises(ValueError):
        OutcomeEvaluator(settings={"backtest": {"friction_multiplier": True}})
    with pytest.raises(ValueError):
        OutcomeEvaluator(settings={"backtest": {"friction_multiplier": "bad"}})

    trade = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        executed_lots=1.0,
        entry_equity=10000.0,
    )
    exit_t = datetime(2026, 1, 6, 14, 0, tzinfo=timezone.utc)
    bar = SimpleNamespace(open=1.1045, high=1.1055, low=1.1040, close=1.1050)

    ev_1x = OutcomeEvaluator(commission_per_lot_usd=7.0, friction_multiplier=1.0)
    ev_2x = OutcomeEvaluator(commission_per_lot_usd=7.0, friction_multiplier=2.0)

    out_1x = ev_1x._calculate_outcome(trade, exit_t, 1.1050, "tp_hit", bar=bar, atr_pips=15.0)
    out_2x = ev_2x._calculate_outcome(trade, exit_t, 1.1050, "tp_hit", bar=bar, atr_pips=15.0)

    assert out_2x["friction_usd"] > out_1x["friction_usd"]
    assert out_2x["pnl_usd"] < out_1x["pnl_usd"]


def test_weekly_consistency_edge_cases_and_compounding_mc() -> None:
    assert compute_weekly_and_robustness_metrics([]).insufficient_sample is True
    assert compute_weekly_and_robustness_metrics([{"pnl_usd": 10}], initial_equity=0.0).insufficient_sample is True
    assert compute_weekly_and_robustness_metrics([{"pnl_usd": 10}]).insufficient_sample is True
    assert (
        compute_weekly_and_robustness_metrics(
            [{"pnl_usd": "bad", "exit_time": "2026-01-05T10:00:00Z"}]
        ).insufficient_sample
        is True
    )
    assert compute_weekly_and_robustness_metrics([{"pnl_usd": 10, "exit_time": "bad"}]).insufficient_sample is True
    assert compute_weekly_and_robustness_metrics([{"exit_time": "2026-01-05T10:00:00Z"}]).insufficient_sample is True
    assert (
        compute_weekly_and_robustness_metrics(
            [{"pnl_usd": 10, "entry_equity": 0.0, "exit_time": "2026-01-05T10:00:00Z"}]
        ).insufficient_sample
        is True
    )
    assert (
        compute_weekly_and_robustness_metrics(
            [{"ret_pct": float("nan"), "exit_time": "2026-01-05T10:00:00Z"}]
        ).insufficient_sample
        is True
    )
    assert _one_sided_p_value(float("nan")) == 1.0

    # Inactive week padding: Week 1 & Week 3 only -> total_weeks == 3, Week 2 padded to 0.0
    trades = [
        SimpleNamespace(pnl_usd=500.0, exit_time=datetime(2026, 1, 5, 12, 0), symbol="EURUSD"),
        SimpleNamespace(pnl_usd=-200.0, exit_time="2026-01-06T12:00:00Z", symbol="GBPUSD"),
        SimpleNamespace(pnl_usd=400.0, exit_time="2026-01-19T12:00:00Z", symbol="EURUSD"),
    ]
    m = compute_weekly_and_robustness_metrics(trades, initial_equity=10000.0, bootstrap_iters=200, mc_iters=200)
    assert m.insufficient_sample is False
    assert m.total_weeks == 3
    assert m.active_weeks == 2
    assert m.min_trades_per_week == 0
    assert m.n_symbols == 2
    assert m.other_symbols_net_negative is True

    # Multiplicative Monte Carlo vs additive distortion: +50% and -40% compound to 0.90 (-10%), not +10%
    comp_trades = [
        {"ret_pct": 0.50, "exit_time": "2026-01-05T12:00:00Z", "symbol": "XAUUSD"},
        {"ret_pct": -0.40, "exit_time": "2026-01-12T12:00:00Z", "symbol": "XAUUSD"},
        {"ret_pct": -0.10, "exit_time": "2026-01-19T12:00:00Z", "symbol": "XAUUSD"},
    ]
    mc_res = compute_weekly_and_robustness_metrics(comp_trades, bootstrap_iters=100, mc_iters=200, ruin_dd_pct=20.0)
    assert mc_res.mc_var99_dd >= mc_res.mc_var95_dd >= 40.0
    assert 0.0 <= mc_res.risk_of_ruin_prob <= 1.0
    assert mc_res.max_consecutive_losing_weeks == 2

    # Single trade & zero-loss PF -> inf
    one = compute_weekly_and_robustness_metrics([{"ret_pct": 0.02, "exit_time": "2026-01-05T12:00:00Z"}])
    assert math.isinf(one.profit_factor)
    assert one.weekly_t_stat == 0.0


@hyp_settings(max_examples=20, deadline=None)
@given(
    rets=st.lists(
        st.floats(min_value=-0.25, max_value=0.35, allow_nan=False, allow_infinity=False),
        min_size=5,
        max_size=25,
    )
)
def test_weekly_consistency_scale_invariance_property(rets: list[float]) -> None:
    base_dt = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
    eq1 = 10000.0
    eq2 = 100000.0
    t1 = []
    t2 = []
    for i, r in enumerate(rets):
        dt = base_dt + timedelta(days=i * 2)
        t1.append({"pnl_usd": r * eq1, "entry_equity": eq1, "exit_time": dt, "symbol": "EURUSD"})
        t2.append({"pnl_usd": r * eq2, "entry_equity": eq2, "exit_time": dt, "symbol": "EURUSD"})

    m1 = compute_weekly_and_robustness_metrics(t1, initial_equity=eq1, bootstrap_iters=50, mc_iters=50, seed=7)
    m2 = compute_weekly_and_robustness_metrics(t2, initial_equity=eq2, bootstrap_iters=50, mc_iters=50, seed=7)

    assert m1.profit_factor == pytest.approx(m2.profit_factor, rel=1e-9)
    assert m1.mc_var95_dd == pytest.approx(m2.mc_var95_dd, rel=1e-9)
    assert m1.mc_var99_dd == pytest.approx(m2.mc_var99_dd, rel=1e-9)
    assert m1.risk_of_ruin_prob == pytest.approx(m2.risk_of_ruin_prob, rel=1e-9)
    assert m1.per_trade_sr == pytest.approx(m2.per_trade_sr, rel=1e-9)
