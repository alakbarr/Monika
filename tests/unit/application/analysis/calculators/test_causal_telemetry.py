"""Unit and Hypothesis property tests for causal SSR telemetry & V6/V7 brackets."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import math
from types import SimpleNamespace
import time

from hypothesis import given, settings as h_settings, strategies as st
import pytest

from monika.application.analysis.calculators.causal_telemetry import (
    build_v6_bracket_options,
    classify_true_yield_curve_regime,
    compute_cross_currency_relative_strength,
    compute_dxy_regime_metrics,
    compute_macro_decoupling_metrics,
    compute_quantitative_checks,
    compute_structural_runway_atr,
    compute_timeframe_ssr_metrics,
    evaluate_anti_falling_knife_guard,
)


def _make_bars(closes: list[float], *, spread: float = 1.0, reverse: bool = False) -> list[dict[str, object]]:
    t0 = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    out: list[dict[str, object]] = []
    for idx, c in enumerate(closes):
        o = closes[idx - 1] if idx > 0 else c
        hi = max(o, c) + spread * 0.5
        lo = max(0.01, min(o, c) - spread * 0.5)
        out.append(
            {
                "timestamp": t0 + timedelta(hours=4 * idx),
                "open": o,
                "high": hi,
                "low": lo,
                "close": c,
            }
        )
    if reverse:
        out.reverse()
    return out


def test_ssr_metrics_fail_closed_and_edge_cases() -> None:
    empty = compute_timeframe_ssr_metrics([])
    assert empty["valid"] is False
    assert empty["n_bars"] == 0

    too_short = compute_timeframe_ssr_metrics(_make_bars([100.0 + i for i in range(10)]))
    assert too_short["valid"] is False
    assert too_short["n_bars"] == 10

    # Zero-spread flat bars + boolean/empty-string/bad-date/high<low/negative inputs -> atr14 is None, z20=0, ibs=0.5
    t0 = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    mixed: list[dict[str, object]] = [
        {
            "timestamp": (t0 + timedelta(hours=i)).isoformat().replace("+00:00", "Z"),
            "open": 100.0,
            "high": 100.0,
            "low": 100.0,
            "close": 100.0,
        }
        for i in range(20)
    ]
    mixed.append(
        {"time": (t0 + timedelta(hours=21)).timestamp(), "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0}
    )
    mixed.append({"date": "not-a-date", "open": 100.0, "high": 98.0, "low": 102.0, "close": 100.0})
    mixed.append({"open": 100.0, "high": 101.0, "low": 99.0, "close": -5.0})
    mixed.append({"close": True})
    mixed.append({"close": ""})
    mixed.append({"close": "100.0"})

    flat_ssr = compute_timeframe_ssr_metrics(mixed)
    assert flat_ssr["valid"] is True
    assert flat_ssr["z20"] == 0.0
    assert flat_ssr["ibs"] == 0.5
    assert flat_ssr["atr14"] is None

    # All invalid bars -> empty after cleaning
    bad_only = compute_timeframe_ssr_metrics(
        [{"close": None}, {"close": float("nan")}, {"high": 5.0, "low": 10.0, "close": 7.0}]
    )
    assert bad_only["valid"] is False
    assert bad_only["n_bars"] == 0

    # Monotonic down flush (exhausts consecutive counter loop cleanly) + unsorted reverse input
    mono_down = compute_timeframe_ssr_metrics(
        _make_bars([200.0 - i * 1.5 for i in range(22)], spread=2.0, reverse=True)
    )
    assert mono_down["valid"] is True
    assert mono_down["consecutive_bear_bars"] == 21
    assert mono_down["consecutive_bull_bars"] == 0
    assert float(mono_down["z20"]) < -1.25
    assert float(mono_down["rsi2"]) < 20.0
    assert mono_down["atr14"] is not None and float(mono_down["atr14"]) > 0.0
    assert mono_down["bar_body_atr"] is not None

    rally_closes = [100.0 + 0.1 * i for i in range(18)] + [103.0, 106.0, 109.0]
    rally_ssr = compute_timeframe_ssr_metrics(_make_bars(rally_closes, spread=2.0))
    assert rally_ssr["consecutive_bull_bars"] >= 3
    assert float(rally_ssr["rsi2"]) > 80.0


def test_dxy_regime_and_cross_currency_strength() -> None:
    short_dxy = compute_dxy_regime_metrics(_make_bars([100.0] * 5))
    assert short_dxy["valid"] is False
    assert short_dxy["usd_polarity"] == "UNKNOWN"

    # Strong overbought USD
    ob = compute_dxy_regime_metrics(_make_bars([100.0] * 16 + [100.5, 101.2, 102.0, 103.1]))
    assert ob["valid"] is True
    assert ob["usd_polarity"] == "USD_STRONG_OVERBOUGHT"

    # Weak oversold USD
    os_dxy = compute_dxy_regime_metrics(_make_bars([103.0] * 16 + [102.5, 101.8, 101.0, 99.8]))
    assert os_dxy["usd_polarity"] == "USD_WEAK_OVERSOLD"

    # Mild strong (0.5 <= z20 < 1.5, 20 < rsi2 < 80)
    mild_strong_seq = [100.0] * 10 + [100.5] * 8 + [100.2, 100.4]
    mild_strong = compute_dxy_regime_metrics(_make_bars(mild_strong_seq))
    assert mild_strong["usd_polarity"] == "USD_STRONG"

    # Mild weak (-1.5 < z20 <= -0.5, 20 < rsi2 < 80)
    mild_weak_seq = [101.0] * 10 + [100.5] * 8 + [100.8, 100.6]
    mild_weak = compute_dxy_regime_metrics(_make_bars(mild_weak_seq))
    assert mild_weak["usd_polarity"] == "USD_WEAK"

    # Strictly neutral (-0.5 < z20 < 0.5, 20 < rsi2 < 80)
    neutral_seq = [100.0 if i % 2 == 0 else 100.1 for i in range(18)] + [99.95, 100.05]
    neutral = compute_dxy_regime_metrics(_make_bars(neutral_seq))
    assert neutral["usd_polarity"] == "NEUTRAL"

    # Cross-currency relative strength
    empty_cs = compute_cross_currency_relative_strength(
        {"US500": _make_bars([5000.0] * 25), "EURUSD": _make_bars([1.1] * 5)}
    )
    assert empty_cs["pairs_used"] == 0

    pair_map = {
        "EURUSD": _make_bars([1.08 + 0.002 * i for i in range(25)]),
        "USDJPY": _make_bars([152.0 - 0.3 * i for i in range(25)]),
        "XAUUSD": _make_bars([2600.0 + 15.0 * i for i in range(25)]),
    }
    rel = compute_cross_currency_relative_strength(pair_map)
    assert rel["pairs_used"] == 3
    assert rel["strongest"] == "XAU"
    assert rel["weakest"] == "USD"


def test_decoupling_and_4quadrant_yield_curve() -> None:
    assert compute_macro_decoupling_metrics([1.0, 2.0])["decoupling_summary"] == "INSUFFICIENT_HISTORY"
    assert compute_macro_decoupling_metrics([0.0, 1.0, 2.0, 3.0, 4.0, 5.0])["corr_dxy_20d"] is None
    assert (
        compute_macro_decoupling_metrics(
            [100.0] * 25,
            dxy_closes=[100.0 + i for i in range(25)],
            real_10y_series=[1.5] * 25,
        )["corr_dxy_20d"]
        is None
    )

    asset = [2600.0 + 10.0 * math.sin(i * 0.6) + 2.0 * i for i in range(30)]
    dxy_orthogonal = [102.0 + 1.5 * math.cos(i * 1.1) for i in range(30)]
    real_series = [1.80 + (0.01 if i % 3 == 0 else -0.005) for i in range(30)]
    dec = compute_macro_decoupling_metrics(asset, dxy_closes=dxy_orthogonal, real_10y_series=real_series)
    assert dec["corr_dxy_20d"] is not None
    assert dec["corr_us10y_real_20d"] is not None
    assert "corr_dxy=" in dec["decoupling_summary"]

    # 4-quadrant yield curve classification including missing-field skip
    assert classify_true_yield_curve_regime([{"two_year": 4.0, "ten_year": 4.2}, {"y2": 4.0}])["regime"] == "UNKNOWN"
    assert (
        classify_true_yield_curve_regime([{"y2": 4.30}, {"y2": 4.30, "y10": 4.40}, {"y2": 3.95, "y10": 4.35}])["regime"]
        == "BULL_STEEPENER"
    )
    assert (
        classify_true_yield_curve_regime([{"y2": 4.10, "y10": 4.20}, {"y2": 4.12, "y10": 4.55}])["regime"]
        == "BEAR_STEEPENER"
    )
    assert (
        classify_true_yield_curve_regime([{"y2": 4.30, "y10": 4.50}, {"y2": 4.25, "y10": 4.10}])["regime"]
        == "BULL_FLATTENER"
    )
    assert (
        classify_true_yield_curve_regime([{"y2": 3.80, "y10": 4.20}, {"y2": 4.15, "y10": 4.22}])["regime"]
        == "BEAR_FLATTENER"
    )
    flat = classify_true_yield_curve_regime([{"y2": 4.20, "y10": 4.00}, {"y2": 4.20, "y10": 4.01}])
    assert flat["regime"] == "FLAT_STABLE"
    assert flat["is_inverted"] is True


def test_runway_anti_knife_quantitative_checks_and_v6_brackets() -> None:
    assert compute_structural_runway_atr(0.0, 10.0) == {"runway_up_atr": None, "runway_dn_atr": None}
    runway = compute_structural_runway_atr(
        2700.0,
        20.0,
        sr_zones=[2740.0, {"price": 2660.0}, {"price": "bad"}, "invalid", -10.0],
        smc_zones=[SimpleNamespace(price=2760.0), SimpleNamespace(price=-5.0), {"high": 2675.0, "low": 2670.0}],
    )
    assert runway["runway_up_atr"] == pytest.approx(2.0, abs=0.01)
    assert runway["runway_dn_atr"] == pytest.approx(1.25, abs=0.01)

    assert compute_structural_runway_atr(100.0, 2.0, sr_zones=[], smc_zones=[]) == {
        "runway_up_atr": None,
        "runway_dn_atr": None,
    }
    assert compute_structural_runway_atr(
        1.0,
        2.807751966605188e-88,
        sr_zones=[5.047476434762313e220],
    ) == {"runway_up_atr": None, "runway_dn_atr": None}
    assert compute_structural_runway_atr(
        1e308,
        1e-100,
        sr_zones=[1.0],
    ) == {"runway_up_atr": None, "runway_dn_atr": None}

    # Clear safe case (no d1_ssr) -> NONE
    clear_guard = evaluate_anti_falling_knife_guard(
        h4_ssr={"valid": True, "z20": -1.5},
        h1_ssr={"valid": True, "ibs": 0.5, "bar_body_atr": 0.2},
        d1_ssr=None,
        macro_crisis_veto=False,
    )
    assert clear_guard["buy_clear"] is True
    assert clear_guard["knife_severity"] == "NONE"

    # Anti-falling-knife guard: falling knife BUY block + macro crisis double block + parabolic SELL block
    knife_res = evaluate_anti_falling_knife_guard(
        h4_ssr={"valid": True, "z20": -1.8},
        h1_ssr={"valid": True, "ibs": 0.12, "bar_body_atr": -1.4},
        d1_ssr={"valid": True, "z20": -2.5, "ibs": 0.15, "bar_body_atr": -1.8},
        macro_crisis_veto=False,
    )
    assert knife_res["buy_clear"] is False
    assert knife_res["knife_severity"] == "ELEVATED"

    crisis_knife = evaluate_anti_falling_knife_guard(
        h4_ssr={"valid": True, "z20": -1.8},
        h1_ssr={"valid": True, "ibs": 0.10, "bar_body_atr": -1.5},
        d1_ssr={"valid": True, "z20": -2.6, "ibs": 0.10, "bar_body_atr": -2.0},
        macro_crisis_veto=True,
    )
    assert crisis_knife["buy_clear"] is False
    assert crisis_knife["knife_severity"] == "EXTREME"

    blowoff_res = evaluate_anti_falling_knife_guard(
        h4_ssr={"valid": True, "z20": 1.8},
        h1_ssr={"valid": True, "ibs": 0.90, "bar_body_atr": 1.4},
        d1_ssr={"valid": True, "z20": 2.5, "ibs": 0.88, "bar_body_atr": 1.8},
        macro_crisis_veto=False,
    )
    assert blowoff_res["sell_clear"] is False
    assert blowoff_res["buy_clear"] is True

    # Quantitative checks: STRICT Separation of Concerns -> NO verdict keys!
    q_usd_quote = compute_quantitative_checks(
        h4_ssr={"valid": True, "z20": -1.6, "rsi2": 8.0},
        h1_ssr={"valid": True, "z20": -1.1, "rsi2": 15.0},
        dxy_regime={"usd_polarity": "USD_STRONG_OVERBOUGHT"},
        runway=runway,
        knife_guard={"buy_clear": True, "sell_clear": True},
        symbol_is_usd_base=False,
        symbol_is_usd_quote=True,
    )
    assert q_usd_quote["h1_flush_sync_buy"] is True
    assert q_usd_quote["dxy_allows_long"] is True
    assert "verdict" not in q_usd_quote
    assert "recommended_verdict" not in q_usd_quote

    q_usd_base = compute_quantitative_checks(
        h4_ssr={"valid": True, "z20": 1.7, "rsi2": 92.0},
        h1_ssr={"valid": True, "z20": 1.2, "rsi2": 85.0},
        dxy_regime={"usd_polarity": "USD_STRONG_OVERBOUGHT"},
        symbol_is_usd_base=True,
        symbol_is_usd_quote=False,
    )
    assert q_usd_base["h1_flush_sync_sell"] is True
    assert q_usd_base["dxy_allows_short"] is True

    q_cross = compute_quantitative_checks(
        h4_ssr={"valid": False},
        h1_ssr={"valid": False},
        symbol_is_usd_base=False,
        symbol_is_usd_quote=False,
    )
    assert q_cross["dxy_allows_long"] is True and q_cross["dxy_allows_short"] is True

    # V6/V7 brackets
    bad_brk = build_v6_bracket_options("XAUUSD", float("nan"), 10.0)
    assert bad_brk["valid"] is False
    with pytest.raises(ValueError):
        build_v6_bracket_options("XAUUSD", 2700.0, 20.0, sl_atr_mult=0.0)
    with pytest.raises(ValueError):
        build_v6_bracket_options("XAUUSD", 2700.0, 20.0, partial_tp1_fraction=1.0)

    brk = build_v6_bracket_options("XAUUSD", 2700.0, 20.0)
    assert brk["valid"] is True
    assert brk["long_option_v7"]["stop_loss"] == 2670.0
    assert brk["long_option_v7"]["tp1_partial"] == 2720.0
    assert brk["long_option_v7"]["tp2_runner"] == 2745.0
    assert brk["long_option_v7"]["rr_runner"] == 1.5
    assert brk["short_option_v7"]["stop_loss"] == 2730.0

    # Regression: subnormal ATR (Hypothesis crash), sub-tick ATR, negative SL/TP, and overflow fail closed
    assert build_v6_bracket_options("EURUSD", 1.0, 5e-324) == {
        "valid": False,
        "error": "degenerate_bracket_after_rounding",
    }
    assert build_v6_bracket_options("EURUSD", 1.0, 1e-8) == {
        "valid": False,
        "error": "degenerate_bracket_after_rounding",
    }
    assert build_v6_bracket_options("EURUSD", 1.0, 2.0) == {
        "valid": False,
        "error": "degenerate_bracket_after_rounding",
    }
    assert build_v6_bracket_options("EURUSD", 1.0, 0.5) == {
        "valid": False,
        "error": "degenerate_bracket_after_rounding",
    }
    assert build_v6_bracket_options("XAUUSD", 1e308, 1e308) == {
        "valid": False,
        "error": "nonfinite_or_overflow_bracket",
    }
    assert build_v6_bracket_options("XAUUSD", 1.7e308, 1e307) == {
        "valid": False,
        "error": "nonfinite_or_overflow_bracket",
    }
    with pytest.raises(ValueError):
        build_v6_bracket_options("XAUUSD", 2700.0, 20.0, sl_atr_mult=float("nan"))
    with pytest.raises(ValueError):
        build_v6_bracket_options("XAUUSD", 2700.0, 20.0, partial_tp1_fraction=float("nan"))


@h_settings(max_examples=80, deadline=None)
@given(
    price=st.floats(allow_nan=True, allow_infinity=True),
    atr=st.floats(allow_nan=True, allow_infinity=True),
    noise=st.lists(st.floats(allow_nan=True, allow_infinity=True), max_size=25),
)
def test_property_causal_telemetry_fail_closed_and_finite(
    price: float,
    atr: float,
    noise: list[float],
) -> None:
    bounded_p = price if (not math.isfinite(price) or abs(price) <= 1e9) else math.copysign(1e6, price)
    bounded_a = atr if (not math.isfinite(atr) or abs(atr) <= 1e7) else math.copysign(1e4, atr)
    brk = build_v6_bracket_options("EURUSD", bounded_p, bounded_a)
    if not brk["valid"]:
        assert isinstance(brk.get("error"), str) and brk["error"]
        if math.isfinite(bounded_p) and bounded_p > 0.0 and math.isfinite(bounded_a) and bounded_a > 0.0:
            assert brk["error"] in {"degenerate_bracket_after_rounding", "nonfinite_or_overflow_bracket"}
        else:
            assert brk["error"] == "invalid_price_or_atr"
    else:
        assert math.isfinite(bounded_p) and bounded_p > 0.0
        assert math.isfinite(bounded_a) and bounded_a > 0.0
        lg = brk["long_option_v7"]
        sh = brk["short_option_v7"]
        assert 0.0 < lg["stop_loss"] < lg["entry"] < lg["tp1_partial"] < lg["tp2_runner"]
        assert 0.0 < sh["tp2_runner"] < sh["tp1_partial"] < sh["entry"] < sh["stop_loss"]
        assert all(
            math.isfinite(float(v))
            for v in (
                lg["stop_loss"],
                lg["entry"],
                lg["tp1_partial"],
                lg["tp2_runner"],
                sh["stop_loss"],
                sh["tp1_partial"],
                sh["tp2_runner"],
            )
        )
        assert lg["rr_runner"] == 1.5
        assert sh["rr_runner"] == 1.5

    rw = compute_structural_runway_atr(bounded_p, bounded_a, sr_zones=noise)
    for val in rw.values():
        assert val is None or (math.isfinite(val) and val >= 0.0)

    bars = [{"open": v, "high": v, "low": v, "close": v} for v in noise]
    ssr = compute_timeframe_ssr_metrics(bars)
    assert isinstance(ssr["valid"], bool)
    if ssr["valid"]:
        assert 0.0 <= float(ssr["rsi2"]) <= 100.0
        assert 0.0 <= float(ssr["ibs"]) <= 1.0


def test_causal_telemetry_throughput_100k_evaluations() -> None:
    t_start = time.perf_counter()
    for i in range(100_000):
        brk = build_v6_bracket_options("XAUUSD", 2650.0 + (i % 100) * 0.1, 18.5)
        assert brk["valid"] is True
    elapsed = time.perf_counter() - t_start
    assert elapsed < 15.0
