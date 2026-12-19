"""Full statement and branch coverage tests for core quant, statistical, and structural calculators."""

from __future__ import annotations

import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np
import pandas as pd
import pytest

from monika.application.analysis.calculators.confluence_calculator import ConfluenceCalculator, calculate_confluence
from monika.application.analysis.calculators.confluence_direction_scorer import build_direction_confluence_scorer
from monika.application.analysis.calculators.confluence_priced_in import (
    _get_cot_alignment_value,
    calculate_priced_in_subscores,
)
from monika.application.analysis.calculators.copula_tail_risk import (
    _kendall_tau_numpy,
    clayton_copula_cdf,
    empirical_cdf,
    evaluate_joint_tail_risk,
    fit_clayton_copula,
    fit_copula_from_tau,
    gumbel_copula_cdf,
)
from monika.application.analysis.calculators.daily_range_calculator import (
    _auto_fetch_h4_atr,
    _classify_volatility_regime,
    _compute_baseline_adr,
    _extract_indicator_atr,
    _trimmed_average,
    compute_daily_range_context,
)
from monika.application.analysis.calculators.economic_surprise import (
    _parse_numeric,
    compute_cesi_index,
    compute_surprise_scores,
)
from monika.application.analysis.calculators.evt_tail_calculator import fit_evt_peaks_over_threshold, fit_gpd_tail
from monika.application.analysis.calculators.garch_volatility import GarchVolatilityEngine
from monika.application.analysis.calculators.intraday_level_optimizer import _score_candidate, compute_optimal_levels
from monika.application.analysis.calculators.invariant_calculator import (
    _extract_zone_direction_and_price,
    _iter_smc_zone_dicts,
    compute_trade_invariants,
    extract_price_precision,
    format_invariants_for_prompt,
    generate_concrete_bracket_options,
    resolve_bracket_choice,
)
from monika.application.analysis.calculators.liquidity_sweep_detector import (
    _confirm_with_volume,
    detect_liquidity_sweep,
)
from monika.application.analysis.calculators.seasonality import SeasonalityCalculator
from monika.application.analysis.calculators.timesfm_alpha import TimesFMAlphaCalculator
from monika.application.analysis.calculators.volume_profile import compute_anchored_vwap, compute_volume_profile


def _mk_ohlcv(
    n: int,
    base: float = 1.1000,
    step: float = 0.0005,
    spread: float = 0.0020,
    vol: float = 100.0,
    start: datetime | None = None,
    tf: str = "H1",
) -> list[dict]:
    t0 = start or datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc)
    return [
        {
            "timestamp": t0 + timedelta(hours=i),
            "timeframe": tf,
            "open": base + i * step,
            "high": base + i * step + spread,
            "low": base + i * step - spread,
            "close": base + i * step + step * 0.5,
            "volume": vol if i < n - 1 else vol * 2.0,
        }
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_confluence_priced_in_and_calculator_and_scorer(db_session, monkeypatch) -> None:
    now_dt = datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: now_dt)
    monkeypatch.setattr("monika.core.primitives.clock.get_simulated_now", lambda: None)

    # _get_cot_alignment_value branches
    assert await _get_cot_alignment_value(db_session, "UNKNOWN_SYM") is None
    with patch("monika.application.analysis.calculators.confluence_priced_in.get_macro_data_port", return_value=None):
        assert await _get_cot_alignment_value(db_session, "EURUSD") is None

    cot_m = SimpleNamespace(
        get_cot_reports=AsyncMock(
            side_effect=[
                [],
                [{"report_date": None}],
                [{"report_date": now_dt - timedelta(days=20), "leveraged_long": 50, "leveraged_short": 50}],
                [{"report_date": now_dt.replace(tzinfo=None), "leveraged_long": 0, "leveraged_short": 0}],
                [{"report_date": now_dt.date(), "leveraged_long": 90, "leveraged_short": 10}],
            ]
        )
    )
    with (
        patch("monika.application.analysis.calculators.confluence_priced_in.get_macro_data_port", return_value=cot_m),
        patch("monika.application.analysis.calculators.confluence_priced_in.cot_extreme_score", return_value=-1),
    ):
        assert await _get_cot_alignment_value(db_session, "EURUSD") is None
        assert await _get_cot_alignment_value(db_session, "EURUSD") is None
        assert await _get_cot_alignment_value(db_session, "EURUSD") is None
        assert await _get_cot_alignment_value(db_session, "EURUSD") is None
        assert await _get_cot_alignment_value(db_session, "EURUSD") == -1

    # calculate_priced_in_subscores branches
    bars_20 = _mk_ohlcv(20, base=1.10, step=0.001, spread=0.001)
    fw_scenarios = [
        [{"probabilities_json": json.dumps({"probabilities": {"a": 88.0, "b": {"probability": 90.0}}})}],
        [{"probabilities_json": json.dumps({"a": 75.0, "b": {"probability": 60.0}})}],
        [{"probabilities_json": json.dumps({"a": 55.0})}],
        [{"probabilities_json": json.dumps({"a": "bad"})}],
        [{"probabilities_json": json.dumps([1, 2])}],
        [{"probabilities_json": "{bad"}],
    ]
    cot_sub_scenarios = [
        [{"report_date": now_dt, "leveraged_long": 95, "leveraged_short": 5}],
        [
            {
                "report_date": (now_dt - timedelta(days=10)).replace(tzinfo=None),
                "leveraged_long": 80,
                "leveraged_short": 20,
            }
        ],
        [{"report_date": (now_dt - timedelta(days=2)).date(), "leveraged_long": 68, "leveraged_short": 32}],
        [{"report_date": now_dt - timedelta(days=20), "leveraged_long": 50, "leveraged_short": 50}],
        [{"report_date": now_dt, "leveraged_long": 0, "leveraged_short": 0}],
        [],
    ]
    atr_sub_scenarios = [
        {"value": {"atr": 0.002}},  # run_up / 0.002 > 5 -> 3
        {"value": 0.006},  # > 3 -> 2
        {"value": 0.008},  # > 2 -> 1
        {"value": None},  # value None -> 0
        {"value": "bad_float"},  # exception caught
        {"value": 0.05},  # ratio <= 2 -> 0
    ]
    p_macro = SimpleNamespace(
        get_fedwatch_probabilities=AsyncMock(side_effect=fw_scenarios),
        get_cot_reports=AsyncMock(side_effect=cot_sub_scenarios),
    )
    p_repo = SimpleNamespace(
        get_latest_indicator=AsyncMock(side_effect=atr_sub_scenarios),
        get_ohlcv_bars_window=AsyncMock(return_value=bars_20),
    )
    with (
        patch("monika.application.analysis.calculators.confluence_priced_in.get_macro_data_port", return_value=p_macro),
        patch(
            "monika.application.analysis.calculators.confluence_priced_in.get_analysis_data_port", return_value=p_repo
        ),
        patch(
            "monika.application.analysis.calculators.confluence_priced_in.cot_extreme_score",
            side_effect=[1, 0, 0, 0],
        ),
    ):
        r_a = await calculate_priced_in_subscores(db_session, "EURUSD", as_of=now_dt)
        r_b = await calculate_priced_in_subscores(db_session, "EURUSD", as_of=now_dt)
        r_c = await calculate_priced_in_subscores(db_session, "EURUSD", as_of=now_dt)
        r_d = await calculate_priced_in_subscores(db_session, "EURUSD", as_of=now_dt)
        r_e = await calculate_priced_in_subscores(db_session, "EURUSD", as_of=now_dt)
        r_f = await calculate_priced_in_subscores(db_session, "UNKNOWNSYM", as_of=now_dt)
        assert (
            r_a["total_auto"] >= 8
            and r_b["cot"] == 1
            and r_c["fedwatch"] == 1
            and r_d["fedwatch"] == 0
            and r_e["momentum"] == 0
            and r_f["total_auto"] == 0
        )

    # calculate_confluence full branches (MarketSnapshot fast path + DB port scalar/str/dict + workspace + pre-hoc + ConfluenceCalculator class)
    snap_fast = SimpleNamespace(indicators={"atr_14": 0.002, "rsi_14": 55.0, "ema_20": 1.11, "ema_50": 1.10})
    fast_svc = SimpleNamespace(get_snapshot=lambda *_a, **_k: snap_fast)
    dxy_weak = [{"close": 99.0}, {"close": 99.5}, {"close": 99.8}, {"close": 100.0}, {"close": 101.0}]
    dxy_strong = [{"close": 102.0}, {"close": 101.0}, {"close": 100.5}, {"close": 100.2}, {"close": 100.0}]
    ws_bars = _mk_ohlcv(25, base=1.10, step=0.0005, start=now_dt - timedelta(days=5))
    c_repo = SimpleNamespace(
        get_latest_indicator=AsyncMock(
            side_effect=[
                # call 2: non-snap DB dict/int/str + ORDER_FLOW
                {"value": {"atr": 0.002}},
                {"value": 52.0},
                {"value": "1.105"},
                {"value": {"ema": 1.100}},
                {"value": {"vpin": 0.4}},
                # call 3: scalar atr, str rsi, dict ema20, scalar ema50
                {"value": 0.0},  # triggers fallback
                {"value": "bad_rsi"},
                {"value": {"value": 1.105}},
                {"value": 1.100},
                None,
            ]
        ),
        get_ohlcv_bars_window=AsyncMock(return_value=ws_bars),
        get_active_smc_zones=AsyncMock(
            return_value={"structure_breaks": [{"direction": "bullish"}], "fvg_zones": [], "order_blocks": []}
        ),
        get_sr_zones=AsyncMock(return_value=[]),
        get_swing_points=AsyncMock(return_value=[]),
        get_latest_pattern_screening=AsyncMock(
            side_effect=[{"confidence": "high", "overall_bias": "bullish"}, RuntimeError("pat boom"), None]
        ),
        resolve_chart_workspace_config=AsyncMock(return_value={"timeframe": "H4"}),
    )
    c_macro = SimpleNamespace(
        get_latest_vix=AsyncMock(return_value={"close": 16.0}),
        get_latest_fundamental_brief=AsyncMock(return_value=None),
        get_latest_dxy=AsyncMock(side_effect=[dxy_strong, dxy_weak, dxy_strong]),
        get_cot_reports=AsyncMock(return_value=[]),
    )
    calc_obj = ConfluenceCalculator(db_session, settings={"trading": {"risk": {"min_rr_ratio": 1.5}}})
    with (
        patch(
            "monika.application.analysis.calculators.confluence_calculator.get_analysis_data_port", return_value=c_repo
        ),
        patch(
            "monika.application.analysis.calculators.confluence_calculator.get_macro_data_port", return_value=c_macro
        ),
        patch("monika.application.analysis.calculators.confluence_priced_in.get_macro_data_port", return_value=c_macro),
        patch(
            "monika.application.services.market_snapshot_service.MarketSnapshotService.get_instance",
            return_value=fast_svc,
        ),
        patch(
            "monika.application.analysis.calculators.confluence_calculator.calculate_priced_in_subscores",
            new=AsyncMock(),
        ),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={"structure_confirmed": True, "valid_for_direction": "buy"}),
        ),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.evaluate_all",
            new=AsyncMock(side_effect=[[], RuntimeError("strat err"), []]),
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new=AsyncMock(return_value={"error": "skip"}),
        ),
        patch(
            "monika.application.services.workspace_chart.evaluate_workspace_indicators",
            return_value={
                "overall": {"bias": "BULLISH", "bullish_count": 3, "bearish_count": 0, "alignment_pct": 80.0}
            },
        ),
    ):
        res_dir = await calc_obj.calculate_score("EURUSD", direction="buy", entry_price=1.1050, sl=1.1020, tp=1.1120)
        assert res_dir["computed_score"] > 0

    # Fallback paths (snapshot fail + StrategyRegistry fail + OHLCV indicator fallback error + pre-hoc price lookup)
    c_repo2 = SimpleNamespace(
        get_latest_indicator=AsyncMock(
            side_effect=[
                {"value": {"atr": 0.002}},
                {"value": 55.0},
                {"value": "1.102"},
                {"value": 1.100},
                {"value": {"vpin": 0.3}},
                {"value": 0.002},
                {"value": "bad_rsi"},
                {"value": {"value": 1.102}},
                {"value": 1.100},
                None,
            ]
        ),
        get_ohlcv_bars_window=AsyncMock(return_value=ws_bars),
        get_active_smc_zones=AsyncMock(return_value={}),
        get_sr_zones=AsyncMock(return_value=[]),
        get_swing_points=AsyncMock(return_value=[]),
        get_latest_pattern_screening=AsyncMock(side_effect=RuntimeError("pat err")),
        resolve_chart_workspace_config=AsyncMock(side_effect=RuntimeError("ws err")),
    )
    with (
        patch(
            "monika.application.analysis.calculators.confluence_calculator.get_analysis_data_port", return_value=c_repo2
        ),
        patch(
            "monika.application.analysis.calculators.confluence_calculator.get_macro_data_port", return_value=c_macro
        ),
        patch("monika.application.analysis.calculators.confluence_priced_in.get_macro_data_port", return_value=c_macro),
        patch(
            "monika.application.services.market_snapshot_service.MarketSnapshotService.get_instance",
            side_effect=RuntimeError("svc down"),
        ),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.evaluate_all",
            new=AsyncMock(side_effect=RuntimeError("q err")),
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new=AsyncMock(return_value={"error": "skip"}),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.compute_ohlcv_indicator_snapshot",
            new=AsyncMock(return_value={"atr_14": 0.002, "rsi_14": 55.0, "ema_20": 1.102, "ema_50": 1.100}),
        ),
    ):
        res_prehoc = await calculate_confluence(
            db_session, "EURUSD", direction=None, as_of=now_dt - timedelta(minutes=5)
        )
        assert res_prehoc["dominant_direction"] in ("buy", "sell", "neutral")

    with (
        patch(
            "monika.application.analysis.calculators.confluence_calculator.get_analysis_data_port", return_value=None
        ),
        patch("monika.application.analysis.calculators.confluence_calculator.get_macro_data_port", return_value=None),
        patch("monika.application.analysis.calculators.confluence_priced_in.get_macro_data_port", return_value=None),
        patch(
            "monika.application.services.market_snapshot_service.MarketSnapshotService.get_instance",
            return_value=SimpleNamespace(get_snapshot=lambda *_a, **_k: None),
        ),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.evaluate_all",
            new=AsyncMock(return_value=[]),
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new=AsyncMock(return_value={"error": "skip"}),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.compute_ohlcv_indicator_snapshot",
            new=AsyncMock(side_effect=RuntimeError("fb down")),
        ),
    ):
        res_empty = await calculate_confluence(db_session, "EURUSD", direction=None, entry_price=1.105, as_of=now_dt)
        assert res_empty["reference_price"] == 1.105
        res_dir_none = await calculate_confluence(db_session, "EURUSD", direction="buy", entry_price=None, as_of=now_dt)
        assert "computed_score" in res_dir_none

    # Stale as_of (>120s skips fast snapshot even if snapshot exists) + DB indicator variants -> OHLCV fallback
    c_repo3 = SimpleNamespace(
        get_latest_indicator=AsyncMock(
            side_effect=[
                {"value": None},
                {"value": {"other": 1.0}},
                {"value": None},
                None,
                {"value": None},
                {"value": None},
                {"value": {"rsi": 52.0}},
                {"value": {"ema": 1.102}},
                {"value": {"value": 1.100}},
                {"value": {"vpin": 0.45}},
            ]
        ),
        get_ohlcv_bars_window=AsyncMock(return_value=ws_bars),
        get_active_smc_zones=AsyncMock(return_value={}),
        get_sr_zones=AsyncMock(return_value=[]),
        get_swing_points=AsyncMock(return_value=[]),
        get_latest_pattern_screening=AsyncMock(return_value={"confidence": "low", "overall_bias": "neutral"}),
        resolve_chart_workspace_config=AsyncMock(return_value=None),
    )
    with (
        patch(
            "monika.application.analysis.calculators.confluence_calculator.get_analysis_data_port", return_value=c_repo3
        ),
        patch("monika.application.analysis.calculators.confluence_calculator.get_macro_data_port", return_value=None),
        patch("monika.application.analysis.calculators.confluence_priced_in.get_macro_data_port", return_value=None),
        patch(
            "monika.application.services.market_snapshot_service.MarketSnapshotService.get_instance",
            return_value=fast_svc,
        ),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.evaluate_all",
            new=AsyncMock(return_value=[]),
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new=AsyncMock(return_value={"error": "skip"}),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.compute_ohlcv_indicator_snapshot",
            new=AsyncMock(return_value={"atr_14": 0.002, "rsi_14": 55.0, "ema_20": 1.102, "ema_50": 1.100}),
        ),
    ):
        res_stale = await calculate_confluence(
            db_session, "EURUSD", direction=None, as_of=now_dt - timedelta(minutes=10)
        )
        assert res_stale["reference_price"] is not None
        res_ohlcv_fb = await calculate_confluence(
            db_session, "EURUSD", direction=None, as_of=now_dt - timedelta(minutes=10)
        )
        assert res_ohlcv_fb["reference_price"] is not None
    # Snapshot with empty indicators triggers empty-indicator fallback path
    with (
        patch(
            "monika.application.analysis.calculators.confluence_calculator.get_analysis_data_port", return_value=None
        ),
        patch("monika.application.analysis.calculators.confluence_calculator.get_macro_data_port", return_value=None),
        patch("monika.application.analysis.calculators.confluence_priced_in.get_macro_data_port", return_value=None),
        patch(
            "monika.application.services.market_snapshot_service.MarketSnapshotService.get_instance",
            return_value=SimpleNamespace(get_snapshot=lambda *_a, **_k: SimpleNamespace(indicators={})),
        ),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.evaluate_all",
            new=AsyncMock(return_value=[]),
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new=AsyncMock(return_value={"error": "skip"}),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.compute_ohlcv_indicator_snapshot",
            new=AsyncMock(return_value={"atr_14": 0.002, "rsi_14": 55.0, "ema_20": 1.102, "ema_50": 1.100}),
        ),
    ):
        res_empty_ind = await calculate_confluence(db_session, "EURUSD", direction="buy", as_of=now_dt)
        assert "computed_score" in res_empty_ind

    # Snapshot get_instance exception within 120s + DB scalar/str/bad-str/non-str variants + empty bar loop (322->328)
    c_repo4 = SimpleNamespace(
        get_latest_indicator=AsyncMock(
            side_effect=[
                # Call A: scalar ATR, str RSI, int EMA20, str EMA50
                {"value": 0.002},
                {"value": "55.0"},
                {"value": 1.102},
                {"value": "1.100"},
                None,
                # Call B: missing ATR, invalid str RSI/EMA20/EMA50
                None,
                {"value": "bad_rsi"},
                {"value": "bad_ema20"},
                {"value": "bad_ema50"},
                None,
                # Call C: non-dict/num/str (list) for RSI, EMA20 & EMA50
                None,
                {"value": ["skip"]},
                {"value": ["skip"]},
                {"value": ["skip"]},
                None,
            ]
        ),
        get_ohlcv_bars_window=AsyncMock(return_value=[]),
        get_active_smc_zones=AsyncMock(return_value={}),
        get_sr_zones=AsyncMock(return_value=[]),
        get_swing_points=AsyncMock(return_value=[]),
        get_latest_pattern_screening=AsyncMock(return_value=None),
        resolve_chart_workspace_config=AsyncMock(return_value=None),
    )
    with (
        patch(
            "monika.application.analysis.calculators.confluence_calculator.get_analysis_data_port", return_value=c_repo4
        ),
        patch("monika.application.analysis.calculators.confluence_calculator.get_macro_data_port", return_value=None),
        patch("monika.application.analysis.calculators.confluence_priced_in.get_macro_data_port", return_value=None),
        patch(
            "monika.application.services.market_snapshot_service.MarketSnapshotService.get_instance",
            side_effect=RuntimeError("snap err"),
        ),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.evaluate_all",
            new=AsyncMock(return_value=[]),
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new=AsyncMock(return_value={"error": "skip"}),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.compute_ohlcv_indicator_snapshot",
            new=AsyncMock(return_value={"atr_14": 0.002, "rsi_14": 55.0, "ema_20": 1.102, "ema_50": 1.100}),
        ),
    ):
        assert "buy_potential_score" in await calculate_confluence(db_session, "EURUSD", direction=None, as_of=now_dt)
        assert "buy_potential_score" in await calculate_confluence(db_session, "EURUSD", direction=None, as_of=now_dt)
        assert "buy_potential_score" in await calculate_confluence(db_session, "EURUSD", direction=None, as_of=now_dt)
    with (
        patch(
            "monika.application.analysis.calculators.confluence_calculator.get_analysis_data_port", return_value=None
        ),
        patch("monika.application.analysis.calculators.confluence_calculator.get_macro_data_port", return_value=None),
        patch("monika.application.analysis.calculators.confluence_priced_in.get_macro_data_port", return_value=None),
        patch(
            "monika.application.services.market_snapshot_service.MarketSnapshotService.get_instance",
            return_value=SimpleNamespace(get_snapshot=lambda *_a, **_k: None),
        ),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.evaluate_all",
            new=AsyncMock(return_value=[]),
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.compute_daily_range_context",
            new=AsyncMock(return_value={"error": "skip"}),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.compute_ohlcv_indicator_snapshot",
            new=AsyncMock(return_value={}),
        ),
    ):
        assert "buy_potential_score" in await calculate_confluence(
            db_session, "EURUSD", direction=None, entry_price=None, as_of=now_dt
        )

    # Exhaustive branches of build_direction_confluence_scorer directly
    adr_valid = {
        "target_tp_min_distance": 0.010,
        "target_tp_max_distance": 0.020,
        "target_sl_min_distance": 0.002,
        "target_sl_max_distance": 0.006,
        "dealing_range_pos": 0.25,
    }
    sigs_buy = [
        SimpleNamespace(valid=False, direction="buy", edge_strength=0.9),
        SimpleNamespace(valid=True, direction="buy", edge_strength=0.8, confidence=0.8),
        SimpleNamespace(valid=True, direction="sell", edge_strength=0.3, confidence=0.3),
    ]
    h4_bars = [
        {"high": 1.15, "low": 1.10, "close": 1.14, "volume": 300.0},
        {"high": 1.13, "low": 1.09, "close": 1.12, "volume": 100.0},
        {"high": 1.13, "low": 1.09, "close": 1.12, "volume": 100.0},
        {"high": 1.13, "low": 1.09, "close": 1.12, "volume": 100.0},
        {"high": 1.13, "low": 1.09, "close": 1.12, "volume": 100.0},
    ]
    swings_ote = [
        {"type": "swing_high", "timestamp": now_dt - timedelta(days=1), "price": 1.2000},
        {"type": "swing_low", "timestamp": now_dt.replace(tzinfo=None) - timedelta(days=2), "price": 1.0000},
    ]
    brief_matrix = {
        "structured_json": json.dumps({"per_asset_macro_matrix": {"EURUSD": {"directional_bias": "strong_bullish"}}})
    }
    brief_ccy_oil = {"structured_json": json.dumps({"currency_bias": {"OIL": "strong_bull", "USD": "bear"}})}
    brief_ccy_gold = {"structured_json": json.dumps({"currency_bias": {"GOLD": "bear", "USD": "strong_bull"}})}
    brief_bad = {"structured_json": "{bad"}

    scorer1 = build_direction_confluence_scorer(
        sweep_result={"structure_confirmed": True, "valid_for_direction": "buy"},
        quant_signals=sigs_buy,
        rsi_val=25.0,
        as_of=datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc),  # overlap
        h4_breaks={"direction": "bullish"},
        d1_breaks={"direction": "bullish"},
        atr_val=0.005,
        fvgs=[{"direction": "bullish", "gap_low": 1.05, "gap_high": 1.06}],
        obs=[{"direction": "bullish", "price_low": 1.05, "price_high": 1.06}],
        sr_zones=[{"price_low": 1.05, "price_high": 1.06}],
        recent_swings=swings_ote,
        recent_h4_bars=h4_bars,
        ema20_val=1.08,
        ema50_val=1.05,
        vix_row={"close": 15.0},
        brief=brief_matrix,
        dxy_trend="weakening",
        min_rr_ratio=1.5,
        intraday_min_sl_atr_mult=1.0,
        risk_cfg={},
        adr_ctx=adr_valid,
        cot_alignment_val=-1,
        symbol="EURUSD",
        settings={},
        of_data={"vpin": 0.4},
        pattern_row={"confidence": "high", "overall_bias": "bullish"},
        ws_eval_result={"overall": {"bias": "BULLISH", "bullish_count": 3, "bearish_count": 0, "alignment_pct": 80.0}},
        specialist_biases={"technical": "bullish", "macro": "bullish", "sentiment": "bearish"},
        confluence_factors=["breakout_expansion", "volume_expansion", "trend_continuation", "momentum_expansion"],
    )
    sc1, iss1, _ = scorer1("buy", 1.055, 1.054, 1.060)  # sl tight + TP below ADR min + OTE buy (1.2-1.055)/0.2=0.725!
    assert sc1 > 0 and iss1

    # Second scorer: opposing/penalty/sell/fail factors/brief branches/specialist states
    for sym_t, brief_t, dxy_t, rsi_t, hour_t, of_t, ws_t, spec_t, cf_t, atr_t in [
        (
            "XAUUSD",
            brief_ccy_gold,
            "strengthening",
            75.0,
            2,
            {"bias": "bearish"},
            {"overall": {"bias": "BULLISH", "bullish_count": 3, "bearish_count": 0, "alignment_pct": 80.0}},
            {"synergy_state": "uncrowded_institutional_synergy", "dominant_bias": "bearish"},
            ["uncrowded_institutional_synergy"],
            0.005,
        ),
        (
            "XTIUSD",
            brief_ccy_oil,
            "strengthening",
            45.0,
            8,
            {"vpin": 0.8},
            {"overall": {"bias": "BEARISH", "bullish_count": 0, "bearish_count": 2, "alignment_pct": 65.0}},
            {"synergy_state": "institutional_contrarian_synergy", "dominant_bias": ""},
            ["breakout_expansion", "volume_expansion", "trend_continuation", "momentum_expansion"],
            0.005,
        ),
        (
            "USDJPY",
            brief_bad,
            "weakening",
            50.0,
            10,
            {},
            {"overall": "bad_triggers_except"},
            {"synergy_state": "institutional_alignment", "dominant_bias": ""},
            None,
            0.0,
        ),
    ]:
        sc_alt = build_direction_confluence_scorer(
            sweep_result={},
            quant_signals=[],
            rsi_val=rsi_t,
            as_of=datetime(2026, 5, 10, hour_t, 15, tzinfo=timezone.utc),
            h4_breaks={"direction": "bearish"},
            d1_breaks={"direction": "bearish"},
            atr_val=atr_t,
            fvgs=[{"direction": "bearish", "gap_low": 2.0, "gap_high": 2.1}],
            obs=[{"direction": "bearish", "price_low": 2.0, "price_high": 2.1}],
            sr_zones=[{"price_low": 0.0, "price_high": 0.0}],
            recent_swings=swings_ote,
            recent_h4_bars=h4_bars,
            ema20_val=None,
            ema50_val=None,
            vix_row={"close": 35.0},
            brief=brief_t,
            dxy_trend=dxy_t,
            min_rr_ratio=1.5,
            intraday_min_sl_atr_mult=1.0,
            risk_cfg={},
            adr_ctx=adr_valid,
            cot_alignment_val=1,
            symbol=sym_t,
            settings={},
            of_data=of_t,
            pattern_row=None,
            ws_eval_result=ws_t,
            specialist_biases=spec_t,
            confluence_factors=cf_t,
        )
        sc_alt("sell", 1.145, 1.155, 1.100)  # TP > max + SL > max + R:R checks + OTE sell (1.145-1.0)/0.2=0.725
        sc_alt("buy", 1.145, 1.142, 1.160)  # counter checks

    # Specialist synergy extra states + confluence_factors specialist tags fallback
    for spec_d, cf_d in [
        ({"synergy_state": "crowded_unanimous_exhaustion", "dominant_bias": ""}, None),
        ({"synergy_state": "crowded_tech_sent_trap_vs_macro", "dominant_bias": ""}, None),
        ({"consensus": "majority_agreement", "synergy_state": "", "dominant_bias": ""}, None),
        (None, ["institutional_contrarian_synergy"]),
        (None, ["institutional_alignment"]),
        (None, ["uncrowded_institutional_synergy"]),
    ]:
        s_sp = build_direction_confluence_scorer(
            sweep_result={},
            quant_signals=[],
            rsi_val=20.0,
            as_of=now_dt,
            h4_breaks=None,
            d1_breaks=None,
            atr_val=0.005,
            fvgs=[],
            obs=[],
            sr_zones=[],
            recent_swings=[],
            recent_h4_bars=[],
            ema20_val=1.0,
            ema50_val=1.1,
            vix_row=None,
            brief={
                "structured_json": json.dumps(
                    {"per_asset_macro_matrix": {"EURUSD": {"directional_bias": "strong_bearish"}}}
                )
            },
            dxy_trend="strengthening",
            min_rr_ratio=2.0,
            intraday_min_sl_atr_mult=1.0,
            risk_cfg={},
            adr_ctx=adr_valid,
            cot_alignment_val=0,
            symbol="EURUSD",
            settings={},
            of_data={},
            pattern_row=None,
            ws_eval_result=None,
            specialist_biases=spec_d,
            confluence_factors=cf_d,
        )
        s_sp("sell", 1.10, 1.104, 1.090)
        s_sp("buy", 1.10, 1.095, 1.101)  # R:R < 0.8*2.0 + SL marginally tight

    # Exhaustive remaining scorer branches (opp_quant > dir_quant, sl_dist=0, marginal rr, FVG sell, OTE edge, failed factors)
    s_edge1 = build_direction_confluence_scorer(
        sweep_result={},
        quant_signals=[
            SimpleNamespace(valid=True, direction="sell", edge_strength=0.9, confidence=0.9),
            SimpleNamespace(valid=True, direction="buy", edge_strength=0.2, confidence=0.2),
            SimpleNamespace(valid=True, direction="buy", edge_strength=0.1, confidence=0.1),
            SimpleNamespace(valid=True, direction="wait", edge_strength=0.9, confidence=0.9),
        ],
        rsi_val=35.0,
        as_of=now_dt,
        h4_breaks=None,
        d1_breaks=None,
        atr_val=0.005,
        fvgs=[{"direction": "bearish", "gap_low": 1.098, "gap_high": 1.102}],
        obs=[{"direction": "bearish", "price_low": 1.098, "price_high": 1.102}],
        sr_zones=[{"price_low": 1.098, "price_high": 1.102}],
        recent_swings=[
            {"type": "swing_high", "timestamp": now_dt, "price": 1.10},
            {"type": "swing_low", "timestamp": now_dt - timedelta(days=20), "price": 1.05},
        ],
        recent_h4_bars=[],
        ema20_val=None,
        ema50_val=None,
        vix_row={"close": 25.0},
        brief={
            "structured_json": json.dumps({"per_asset_macro_matrix": {"EURUSD": {"directional_bias": "mild_bullish"}}})
        },
        dxy_trend="neutral",
        min_rr_ratio=2.0,
        intraday_min_sl_atr_mult=1.0,
        risk_cfg={},
        adr_ctx={},
        cot_alignment_val=0,
        symbol="EURUSD",
        settings={},
        of_data={"vpin": 0.6},
        pattern_row={"confidence": "low", "overall_bias": "neutral"},
        ws_eval_result={"overall": {"bias": "NEUTRAL", "bullish_count": 1, "bearish_count": 0, "alignment_pct": 50.0}},
        specialist_biases={"consensus": "none", "synergy_state": "", "dominant_bias": ""},
        confluence_factors=["breakout_expansion", "volume_expansion", "trend_continuation", "momentum_expansion"],
    )
    s_edge1("buy", 1.10, 1.10, 1.11)  # sl_dist == 0
    s_edge1("sell", 1.10, 1.105, 1.092)  # marginal rr 1.6 + sell FVG/OB + failed factors (zone_anchored True)

    s_swing_str = build_direction_confluence_scorer(
        sweep_result={},
        quant_signals=[],
        rsi_val=50.0,
        as_of=now_dt,
        h4_breaks=None,
        d1_breaks=None,
        atr_val=0.005,
        fvgs=[],
        obs=[],
        sr_zones=[],
        recent_swings=[
            {"type": "swing_high", "timestamp": "bad-ts", "price": 1.10},
            {"type": "swing_low", "timestamp": now_dt, "price": 1.05},
        ],
        recent_h4_bars=[],
        ema20_val=None,
        ema50_val=None,
        vix_row=None,
        brief=None,
        dxy_trend="neutral",
        min_rr_ratio=2.0,
        intraday_min_sl_atr_mult=1.0,
        risk_cfg={},
        adr_ctx={},
        cot_alignment_val=0,
        symbol="EURUSD",
        settings={},
        of_data={},
        pattern_row=None,
        ws_eval_result=None,
        specialist_biases={},
        confluence_factors=None,
    )
    s_swing_str("buy", 1.10, 1.094, 1.120)

    s_edge2 = build_direction_confluence_scorer(
        sweep_result={},
        quant_signals=[SimpleNamespace(valid=True, direction="buy", edge_strength=0.2, confidence=0.2)],
        rsi_val=35.0,
        as_of=now_dt,
        h4_breaks=None,
        d1_breaks=None,
        atr_val=0.005,
        fvgs=[],
        obs=[],
        sr_zones=[],
        recent_swings=[
            {"type": "swing_high", "timestamp": now_dt, "price": 1.10},
            {"type": "swing_high", "timestamp": now_dt, "price": 1.05},
        ],
        recent_h4_bars=[],
        ema20_val=None,
        ema50_val=None,
        vix_row={"close": 25.0},
        brief={
            "structured_json": json.dumps({"per_asset_macro_matrix": {"EURUSD": {"directional_bias": "mild_bearish"}}})
        },
        dxy_trend="neutral",
        min_rr_ratio=2.0,
        intraday_min_sl_atr_mult=1.0,
        risk_cfg={},
        adr_ctx={},
        cot_alignment_val=0,
        symbol="EURUSD",
        settings={},
        of_data={},
        pattern_row={"confidence": "high", "overall_bias": "bullish"},
        ws_eval_result={"overall": {"bias": "BULLISH", "bullish_count": 1, "bearish_count": 1, "alignment_pct": 55.0}},
        specialist_biases={},
        confluence_factors=["breakout_expansion", "volume_expansion", "trend_continuation", "momentum_expansion"],
    )
    s_edge2("buy", 1.10, 1.094, 1.120)  # failed all 4 factors with zone_anchored=False + ws align 55%
    s_edge2("sell", 1.10, 1.106, 1.080)  # sell rsi 35 + non-strong bearish + wrong-side pattern + ws opposed len=2

    s_edge3 = build_direction_confluence_scorer(
        sweep_result={},
        quant_signals=[],
        rsi_val=50.0,
        as_of=now_dt,
        h4_breaks=None,
        d1_breaks=None,
        atr_val=0.005,
        fvgs=[],
        obs=[],
        sr_zones=[],
        recent_swings=[
            {"type": "swing_high", "timestamp": now_dt, "price": 1.10},
            {"type": "swing_low", "timestamp": now_dt, "price": 1.10},
        ],
        recent_h4_bars=[],
        ema20_val=None,
        ema50_val=None,
        vix_row=None,
        brief={"structured_json": json.dumps({"per_asset_macro_matrix": {"GBPUSD": {"directional_bias": "neutral"}}})},
        dxy_trend="neutral",
        min_rr_ratio=2.0,
        intraday_min_sl_atr_mult=1.0,
        risk_cfg={},
        adr_ctx={},
        cot_alignment_val=0,
        symbol="GBPUSD",
        settings={},
        of_data={},
        pattern_row=None,
        ws_eval_result={"overall": {"bias": "BULLISH", "bullish_count": 1, "bearish_count": 1, "alignment_pct": 80.0}},
        specialist_biases={},
        confluence_factors=None,
    )
    s_edge3("buy", 1.10, 1.094, 1.120)
    s_edge3("sell", 1.10, 1.106, 1.080)  # sell + neutral asset_bias + ws total_dir=2 opposed
    s_edge3_sb = build_direction_confluence_scorer(
        sweep_result={},
        quant_signals=[],
        rsi_val=50.0,
        as_of=now_dt,
        h4_breaks=None,
        d1_breaks=None,
        atr_val=0.005,
        fvgs=[],
        obs=[],
        sr_zones=[],
        recent_swings=[],
        recent_h4_bars=[],
        ema20_val=None,
        ema50_val=None,
        vix_row=None,
        brief={"structured_json": json.dumps({"currency_bias": {"EUR": "strong_bear", "USD": "strong_bull"}})},
        dxy_trend="neutral",
        min_rr_ratio=2.0,
        intraday_min_sl_atr_mult=1.0,
        risk_cfg={},
        adr_ctx={},
        cot_alignment_val=0,
        symbol="EURUSD",
        settings={},
        of_data={},
        pattern_row=None,
        ws_eval_result=None,
        specialist_biases={},
        confluence_factors=None,
    )
    sb_score, _, _ = s_edge3_sb("sell", 1.10, 1.106, 1.080)
    assert sb_score >= 3

    for sym_c, c_bias in [
        ("GBPUSD", {"OIL": "bull"}),
        ("EURUSD", {"EUR": "bull", "USD": "neutral"}),
        ("EURUSD", {"EUR": "bear", "USD": "neutral"}),
        ("EURUSD", {}),
    ]:
        s_ccy = build_direction_confluence_scorer(
            sweep_result={},
            quant_signals=[],
            rsi_val=50.0,
            as_of=now_dt,
            h4_breaks=None,
            d1_breaks=None,
            atr_val=0.005,
            fvgs=[],
            obs=[],
            sr_zones=[],
            recent_swings=[],
            recent_h4_bars=[],
            ema20_val=None,
            ema50_val=None,
            vix_row=None,
            brief={"structured_json": json.dumps({"currency_bias": c_bias})},
            dxy_trend="neutral",
            min_rr_ratio=2.0,
            intraday_min_sl_atr_mult=1.0,
            risk_cfg={},
            adr_ctx={},
            cot_alignment_val=0,
            symbol=sym_c,
            settings={},
            of_data={},
            pattern_row=None,
            ws_eval_result=None,
            specialist_biases={},
            confluence_factors=None,
        )
        s_ccy("buy", 1.10, 1.094, 1.120)
        s_ccy("sell", 1.10, 1.106, 1.080)


def test_copula_evt_garch_seasonality_timesfm_invariants(monkeypatch) -> None:
    # Copula tail risk
    assert _kendall_tau_numpy(np.array([1.0]), np.array([1.0])) == 0.0
    assert np.all(np.isnan(empirical_cdf(np.array([1.0, 2.0, 3.0]))))
    cdf = empirical_cdf(np.array([1.0, np.nan, 2.0, 3.0, 4.0, 5.0]))
    assert np.isnan(cdf[1]) and 0.0 < cdf[0] < 1.0

    with pytest.raises(ValueError):
        clayton_copula_cdf(0.1, 0.1, 0.0)
    assert isinstance(clayton_copula_cdf(0.1, 0.2, 2.0), float)
    assert isinstance(clayton_copula_cdf(np.array([0.1, 0.2]), np.array([0.1, 0.2]), 2.0), np.ndarray)

    with pytest.raises(ValueError):
        gumbel_copula_cdf(0.1, 0.1, 0.5)
    assert isinstance(gumbel_copula_cdf(0.1, 0.2, 2.0), float)
    assert isinstance(gumbel_copula_cdf(np.array([0.1, 0.2]), np.array([0.1, 0.2]), 2.0), np.ndarray)

    assert fit_copula_from_tau(np.array([0.1, 0.2]), np.array([0.1, 0.2])) == (0.0, 0.0)
    x_inc = np.linspace(0.05, 0.95, 20)
    assert fit_copula_from_tau(x_inc, x_inc[::-1]) == (0.0, 0.0)
    assert fit_copula_from_tau(x_inc, x_inc, "clayton")[0] > 0
    assert fit_copula_from_tau(x_inc, x_inc, "gumbel")[0] > 1.0
    with pytest.raises(ValueError):
        fit_copula_from_tau(x_inc, x_inc, "bad_copula")

    monkeypatch.setattr(
        "monika.application.analysis.calculators.copula_tail_risk._kendall_tau_numpy",
        lambda *_a: float("nan"),
    )
    assert fit_copula_from_tau(x_inc, x_inc) == (0.0, 0.0)
    monkeypatch.undo()

    assert evaluate_joint_tail_risk(pd.Series([0.01] * 5), pd.Series([0.01] * 5))["risk_level"] == "INSUFFICIENT_DATA"
    s_a = pd.Series(np.linspace(-0.05, 0.05, 30))
    s_b = pd.Series(np.linspace(-0.04, 0.04, 30))
    assert evaluate_joint_tail_risk(s_a, s_b, tail_quantile=0.05)["risk_level"] == "ELEVATED_CRASH_RISK"
    assert (
        evaluate_joint_tail_risk(s_a, s_b.iloc[::-1].reset_index(drop=True), tail_quantile=0.05)["risk_level"]
        == "NORMAL"
    )
    with (
        patch("monika.application.analysis.calculators.copula_tail_risk.fit_copula_from_tau", return_value=(1.0, 0.5)),
        patch("monika.application.analysis.calculators.copula_tail_risk.clayton_copula_cdf", return_value=0.006),
    ):
        assert evaluate_joint_tail_risk(s_a, s_b, tail_quantile=0.05)["risk_level"] == "MODERATE_TAIL_DEPENDENCE"
    assert "theta" in fit_clayton_copula(s_a, s_b)

    # EVT Tail Calculator
    assert fit_gpd_tail(np.array([0.01] * 10)).tail_class == "unknown"
    assert fit_gpd_tail(np.array([0.01] * 60)).tail_class == "unknown"  # <20 negative losses
    rng = np.random.default_rng(1)
    big_rets = np.concatenate([rng.normal(0.001, 0.01, 200), -np.linspace(0.02, 0.25, 40)])
    assert fit_evt_peaks_over_threshold(big_rets, quantile=0.99)["tail_risk_regime"] == "unknown"  # <8 exceedances
    prof = fit_evt_peaks_over_threshold(big_rets, quantile=0.80)
    assert prof["exceedance_count"] >= 8
    # Bounded + fallback Hosking-Wallis (stats.genpareto.fit raises OR out of bounds + flat variance)
    with (
        patch.dict("os.environ", {"MONIKA_DISABLE_RUST_ACCEL": "1"}),
        patch("monika.application.analysis.calculators.evt_tail_calculator.stats") as st_m,
    ):
        st_m.genpareto.fit.return_value = (5.0, 0.0, 0.1)  # rejected -> HW fallback + zero-var exceedances
        fit_gpd_tail(
            np.concatenate([np.ones(60) * 0.01, np.ones(20) * -0.02, np.ones(20) * -0.05]),
            quantile_threshold=0.5,
        )
        st_m.genpareto.fit.side_effect = RuntimeError("fit fail")
        fit_gpd_tail(big_rets, quantile_threshold=0.80)
        st_m.genpareto.fit.side_effect = None
        st_m.genpareto.fit.return_value = (0.5, 0.0, 0.02)
        assert fit_gpd_tail(big_rets, quantile_threshold=0.80, significance_sigmas=0.1).risk_sizing_multiplier == 0.5
        st_m.genpareto.fit.return_value = (0.25, 0.0, 0.02)
        assert fit_gpd_tail(big_rets, quantile_threshold=0.80, significance_sigmas=0.1).risk_sizing_multiplier == 0.75
        st_m.genpareto.fit.return_value = (-0.5, 0.0, 0.02)
        assert fit_gpd_tail(big_rets, quantile_threshold=0.80, significance_sigmas=0.1).tail_class == "bounded"

    import monika.application.analysis.calculators.evt_tail_calculator as evt_mod

    monkeypatch.setitem(sys.modules, "scipy", None)
    monkeypatch.setitem(sys.modules, "scipy.stats", None)
    try:
        importlib.reload(evt_mod)
        assert evt_mod._HAS_SCIPY is False
        res_no_scipy = evt_mod.fit_gpd_tail(big_rets, quantile_threshold=0.80)
        assert res_no_scipy.tail_class != ""
    finally:
        monkeypatch.undo()
        importlib.reload(evt_mod)

    # GARCH Volatility
    assert GarchVolatilityEngine.estimate_garch11([1.1] * 10).status == "ERROR"
    assert GarchVolatilityEngine.estimate_garch11(np.array([0.01] * 10), is_returns=True).status == "ERROR"
    assert GarchVolatilityEngine.estimate_garch11(pd.Series([1.1] * 35)).model_type == "ZERO_VARIANCE_BASELINE"
    prices_v = 100.0 + np.cumsum(rng.normal(0.0, 1.0, 80)) * 0.5
    prices_v = np.maximum(prices_v, 10.0)
    g_ok = GarchVolatilityEngine.estimate_garch11(list(prices_v))
    assert g_ok.status in ("SUCCESS", "FALLBACK")
    fake_res = SimpleNamespace(
        convergence_flag=0,
        params=pd.Series({"omega": 0.1, "alpha[1]": 0.1, "beta[1]": 0.8}),
        conditional_volatility=np.array([1.0, 2.0, 3.0, 1.5]),
        forecast=lambda horizon=1: SimpleNamespace(variance=pd.DataFrame({"h.1": [0.0001]})),
        aic=10.0,
        bic=12.0,
        loglikelihood=-4.0,
        rsquared=0.1,
    )
    fake_am = SimpleNamespace(fit=lambda **_k: fake_res)
    with (
        patch.dict("os.environ", {"MONIKA_DISABLE_RUST_ACCEL": "1"}),
        patch("monika.application.analysis.calculators.garch_volatility.arch_model", return_value=fake_am),
    ):
        assert GarchVolatilityEngine.estimate_garch11(prices_v).volatility_regime == "LOW"
        fake_res.forecast = lambda horizon=1: SimpleNamespace(variance=pd.DataFrame({"h.1": [100.0]}))
        assert GarchVolatilityEngine.estimate_garch11(prices_v).volatility_regime == "EXTREME"
        fake_res.forecast = lambda horizon=1: SimpleNamespace(variance=pd.DataFrame({"h.1": [6.25]}))
        assert GarchVolatilityEngine.estimate_garch11(prices_v).volatility_regime == "HIGH"
        fake_res.forecast = lambda horizon=1: SimpleNamespace(variance=pd.DataFrame({"h.1": [2.25]}))
        assert GarchVolatilityEngine.estimate_garch11(prices_v).volatility_regime == "NORMAL"
        fake_res.convergence_flag = 1
        assert GarchVolatilityEngine.estimate_garch11(prices_v).status == "FALLBACK"
    with (
        patch.dict("os.environ", {"MONIKA_DISABLE_RUST_ACCEL": "1"}),
        patch("monika.application.analysis.calculators.garch_volatility.ARCH_AVAILABLE", False),
    ):
        assert GarchVolatilityEngine.estimate_garch11(prices_v).status == "FALLBACK"

    import monika.application.analysis.calculators.garch_volatility as garch_mod

    monkeypatch.setitem(sys.modules, "arch", None)
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    try:
        importlib.reload(garch_mod)
        assert garch_mod.ARCH_AVAILABLE is False
        assert garch_mod.GarchVolatilityEngine.estimate_garch11(prices_v).status == "FALLBACK"
    finally:
        monkeypatch.undo()
        importlib.reload(garch_mod)

    # Seasonality
    assert "error" in SeasonalityCalculator.compute_monthly_seasonality(pd.DataFrame({"close": [1.0]}))
    assert "error" in SeasonalityCalculator.compute_day_of_week_seasonality(pd.DataFrame({"close": [1.0]}))
    assert "error" in SeasonalityCalculator.compute_monthly_seasonality(pd.DataFrame({"close": list(range(35))}))
    assert "error" in SeasonalityCalculator.compute_day_of_week_seasonality(pd.DataFrame({"close": list(range(25))}))
    dt_same_m = pd.DataFrame(
        {"time": pd.date_range("2026-05-01", periods=35, freq="h"), "close": np.linspace(1.0, 1.1, 35)}
    )
    assert "error" in SeasonalityCalculator.compute_monthly_seasonality(dt_same_m)  # len(monthly_df) == 0
    dt_same_dow = pd.DataFrame(
        {
            "time": [datetime(2026, 5, 4, tzinfo=timezone.utc) + timedelta(weeks=i) for i in range(25)],
            "close": np.linspace(1.0, 1.1, 25),
        }
    )
    assert SeasonalityCalculator.compute_day_of_week_seasonality(dt_same_dow)["status"] == "success"
    m_missing = pd.DataFrame({"timestamp": pd.date_range("2026-01-01", "2026-03-31", freq="D"), "close": np.ones(90)})
    assert "NO_DATA" in {
        v["tendency"]
        for v in SeasonalityCalculator.compute_monthly_seasonality(m_missing)["monthly_seasonality"].values()
    }
    assert (
        SeasonalityCalculator.compute_monthly_seasonality(
            pd.DataFrame({"timestamp": pd.date_range("2025-01-01", periods=35, freq="MS"), "close": np.ones(35)})
        )["status"]
        == "success"
    )
    assert (
        SeasonalityCalculator.compute_day_of_week_seasonality(
            pd.DataFrame({"timestamp": pd.date_range("2026-01-01", periods=30, freq="D"), "close": np.ones(30)})
        )["status"]
        == "success"
    )
    dt_idx = pd.date_range("2024-01-01", "2025-12-31", freq="D")
    closes_s = 1.0 + 0.05 * np.sin(np.arange(len(dt_idx)) / 30.0)
    df_ts = pd.DataFrame({"timestamp": dt_idx, "close": closes_s})
    df_time = pd.DataFrame({"time": dt_idx, "close": closes_s})
    df_idx = pd.DataFrame({"close": closes_s}, index=dt_idx)
    assert SeasonalityCalculator.compute_monthly_seasonality(df_ts)["status"] == "success"
    assert SeasonalityCalculator.compute_monthly_seasonality(df_time)["status"] == "success"
    assert SeasonalityCalculator.compute_monthly_seasonality(df_idx)["status"] == "success"
    assert SeasonalityCalculator.compute_day_of_week_seasonality(df_ts)["status"] == "success"
    assert SeasonalityCalculator.compute_day_of_week_seasonality(df_time)["status"] == "success"
    assert SeasonalityCalculator.compute_day_of_week_seasonality(df_idx)["status"] == "success"

    # TimesFM Alpha
    assert TimesFMAlphaCalculator.calculate_skew_from_quantiles({})["valid"] is False
    assert TimesFMAlphaCalculator.calculate_skew_from_quantiles({"q10": 1.0})["valid"] is False
    assert TimesFMAlphaCalculator.calculate_skew_from_quantiles({"q10": 1.2, "q50": 1.1, "q90": 1.3})["valid"] is False
    assert (
        TimesFMAlphaCalculator.calculate_skew_from_quantiles({"q10": "bad", "q50": 1.1, "q90": 1.3})["valid"] is False
    )
    assert (
        TimesFMAlphaCalculator.calculate_skew_from_quantiles({"q10": 1.0, "q50": 1.0, "q90": 1.0})["skew_ratio"] == 1.0
    )
    assert (
        TimesFMAlphaCalculator.calculate_skew_from_quantiles({"q10": 1.0, "q50": 1.0, "q90": 1.1})["bias"]
        == "BULLISH_EXPANSION"
    )
    res_bull = TimesFMAlphaCalculator.calculate_skew_from_quantiles(
        {"q10": [1.08], "q50": [1.10], "q90": [1.15]}, current_price=1.09
    )
    res_bear = TimesFMAlphaCalculator.calculate_skew_from_quantiles(
        {"q10": 1.05, "q50": 1.10, "q90": 1.11}, current_price=1.09
    )
    res_neut = TimesFMAlphaCalculator.calculate_skew_from_quantiles({"q10": 1.08, "q50": 1.10, "q90": 1.12})
    assert TimesFMAlphaCalculator.get_sizing_multiplier({}, "buy") == 1.0
    assert TimesFMAlphaCalculator.get_sizing_multiplier(res_bull, "BUY") == 1.15
    assert TimesFMAlphaCalculator.get_sizing_multiplier(res_bear, "BUY") == 0.80
    assert TimesFMAlphaCalculator.get_sizing_multiplier(res_bear, "SELL") == 1.15
    assert TimesFMAlphaCalculator.get_sizing_multiplier(res_bull, "SELL") == 0.80
    assert TimesFMAlphaCalculator.get_sizing_multiplier(res_neut, "BUY") == 1.0
    assert TimesFMAlphaCalculator.get_sizing_multiplier(res_neut, "SELL") == 1.0
    assert TimesFMAlphaCalculator.get_sizing_multiplier(res_neut, "WAIT") == 1.0
    assert "Not available" in TimesFMAlphaCalculator.format_for_prompt({})
    assert "Not available" in TimesFMAlphaCalculator.format_for_prompt({"valid": False})
    assert "TIMESFM 3.0" in TimesFMAlphaCalculator.format_for_prompt(res_bull)
    assert "TIMESFM 3.0" in TimesFMAlphaCalculator.format_for_prompt(res_bear)
    assert "TIMESFM 3.0" in TimesFMAlphaCalculator.format_for_prompt(res_neut)

    # Invariant Calculator
    for sym_p, exp_p in [("USDJPY", 3), ("XAUUSD", 2), ("BTCUSD", 1), ("EURUSD", 5)]:
        assert extract_price_precision(sym_p) == exp_p
    zones_mix = [
        "bad",
        {"mitigated": True, "direction": "bull", "price": 1.0},
        {"direction": "bull", "price": None, "level": None},
        {"direction": "bull", "price": 1.1000},
        {"direction": "bullish", "gap_low": 1.09, "gap_high": 1.10},
        {"direction": "bearish", "price_low": 1.11, "price_high": 1.12},
        {"type": "demand", "price": "bad"},
        {"type": "bullish", "price_low": 1.095},
        {"type": "supply", "level": 1.115},
    ]
    assert len(_iter_smc_zone_dicts({"zones": zones_mix, "order_blocks": [], "fvg_zones": "bad"})) == 7
    for z in zones_mix[2:]:
        _extract_zone_direction_and_price(z)
    inv_fx = compute_trade_invariants(
        "EURUSD",
        1.1000,
        0.0020,
        0.0080,
        smc_zones=zones_mix,
        sr_zones={"sr_zones": [1.1000, 1.1010, {"price": "bad"}, "str_skip"]},
        timesfm_envelope={"q90": "bad", "q10": "bad"},
        regime_classification="BULLISH_IMPULSE",
        h4_impulse_atr=1.5,
    )
    compute_trade_invariants(
        "EURUSD",
        1.1000,
        0.0020,
        0.0080,
        timesfm_envelope={"q90": None, "q10": None},
    )
    compute_trade_invariants(
        "EURUSD",
        1.1000,
        0.0020,
        0.0080,
        timesfm_envelope={"q90": 1.0500, "q10": 1.1500},
    )
    inv_btc = compute_trade_invariants(
        "BTCUSD",
        50000.0,
        0.0,
        0.0,
        sr_zones=[50100.0],
        timesfm_envelope={"q90": 51000.0, "q10": 49000.0},
        regime_classification="BEARISH_IMPULSE",
        h4_impulse_atr=-2.0,
    )
    assert "long_option_a" in inv_fx["bracket_options"] and inv_btc["precision"] == 1
    inv_no_tfm = compute_trade_invariants("EURUSD", 1.10, 0.002, 0.005, smc_zones=[{"type": "supply", "price": 1.1005}])
    assert "STRUCTURAL ANCHORS" in format_invariants_for_prompt(inv_no_tfm)
    assert "RECOMMENDED BUY" in format_invariants_for_prompt(
        {
            **inv_fx,
            "structural_anchors": [],
            "bracket_options": {},
            "optimal_buy": {"entry_price": 1.1, "sl": 1.09, "tp1": 1.12, "selected_rr": 2.0},
            "optimal_sell": {"entry_price": 1.1, "sl": 1.11, "tp1": 1.08, "selected_rr": 2.0},
        }
    )
    b_tiny = generate_concrete_bracket_options("EURUSD", 0.0005, 0.001, 0.002, noise_buffer_atr=5.0, target_rr=5.0)
    generate_concrete_bracket_options("BTCUSD", 50000.0, 0.06, 0.06, noise_buffer_atr=0.2)
    generate_concrete_bracket_options("BTCUSD", 1.0, 0.051, 0.01, noise_buffer_atr=1.0, target_rr=1.6)
    assert resolve_bracket_choice(None, b_tiny) is None
    assert resolve_bracket_choice("OPTION_A", b_tiny) == b_tiny["long_option_a"]
    assert resolve_bracket_choice("OPTION_B", b_tiny) == b_tiny["short_option_b"]
    assert resolve_bracket_choice("custom_opt", {"custom_opt": {"name": "X"}}) == {"name": "X"}
    assert resolve_bracket_choice("NAMED", {"other": {"name": "NAMED"}}) == {"name": "NAMED"}
    assert resolve_bracket_choice("missing", {"other": {"name": "Y"}}) is None


@pytest.mark.asyncio
async def test_daily_range_economic_surprise_level_optimizer_sweep_volume(db_session, monkeypatch) -> None:
    now_dt = datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: now_dt)
    monkeypatch.setattr("monika.core.primitives.clock.get_simulated_now", lambda: now_dt)
    monkeypatch.setattr("monika.core.primitives.clock.is_simulated", lambda: False)

    # Daily range calculator unit helpers + async paths
    assert _trimmed_average([]) == 0.0 and _trimmed_average(["bad"]) == 0.0
    assert _trimmed_average([1.0, 2.0, 3.0]) == 2.0
    assert _trimmed_average([1.0, 2.0, 3.0, 4.0, 100.0]) == 2.5
    assert _classify_volatility_regime(0.01, None) == ("normal", 1.0)
    assert _classify_volatility_regime(0.02, 0.01)[0] == "expanding_fast"
    assert _classify_volatility_regime(0.012, 0.01)[0] == "expanding"
    assert _classify_volatility_regime(0.005, 0.01)[0] == "contracting_fast"
    assert _classify_volatility_regime(0.008, 0.01)[0] == "contracting"
    assert _classify_volatility_regime(0.01, 0.01)[0] == "normal"

    assert _extract_indicator_atr(None) is None
    assert _extract_indicator_atr(SimpleNamespace(value_json="{bad", value=None)) is None
    assert _extract_indicator_atr(SimpleNamespace(value_json=json.dumps({"atr": 0.002}))) == 0.002
    assert _extract_indicator_atr(SimpleNamespace(value_json=0.003)) == 0.003
    assert _extract_indicator_atr(SimpleNamespace(value_json=None, value=0.004)) == 0.004

    with patch(
        "monika.application.analysis.calculators.daily_range_calculator.get_analysis_data_port", return_value=None
    ):
        assert await _compute_baseline_adr(db_session, "EURUSD", 10) is None
        assert "error" in await compute_daily_range_context(db_session, "EURUSD")

    d1_forming = [{"timestamp": now_dt, "open": 1.10, "high": 1.15, "low": 1.09, "close": 1.11}] + [
        {"timestamp": now_dt - timedelta(days=i + 1), "open": 1.10, "high": 1.11, "low": 1.10, "close": 1.105}
        for i in range(6)
    ]
    d1_not_today = [
        {
            "timestamp": (now_dt - timedelta(days=i + 1)).replace(tzinfo=None),
            "open": 1.10,
            "high": 1.11,
            "low": 1.10,
            "close": 1.105,
        }
        for i in range(6)
    ]
    d1_flat = [
        {"timestamp": now_dt - timedelta(days=i + 1), "open": 1.10, "high": 1.10, "low": 1.10, "close": 1.10}
        for i in range(5)
    ]
    h1_day = _mk_ohlcv(5, base=1.10, step=0.001, spread=0.005, start=now_dt.replace(hour=0, minute=0), tf="H1")
    h4_bars = [
        {"timeframe": "H4", "high": 1.11, "low": 1.10, "close": 1.105},
        {"timeframe": None, "timestamp": now_dt, "high": 1.11, "low": 1.10, "close": None},
    ]

    class _TfmExp:
        def __init__(self, _s: dict) -> None:
            pass

        async def get_latest_forecast(self, *_a, **_k) -> dict:
            return {"is_fallback": False, "expected_range": 0.02, "volatility_expansion_ratio": 1.4}

    class _TfmSqz:
        def __init__(self, _s: dict) -> None:
            pass

        async def get_latest_forecast(self, *_a, **_k) -> dict:
            return {"is_fallback": False, "expected_range": 0.005, "volatility_expansion_ratio": 0.5}

    repo_dr = SimpleNamespace(
        get_ohlcv_bars_window=AsyncMock(side_effect=[d1_forming, h1_day, h4_bars]),
        get_ohlcv_bars=AsyncMock(side_effect=[d1_forming * 2]),
        get_latest_indicator=AsyncMock(side_effect=[{"value": 0.004}]),
    )
    repo_dr2 = SimpleNamespace(
        get_ohlcv_bars_window=AsyncMock(side_effect=[d1_not_today, h4_bars, d1_forming[:3], d1_flat]),
        get_ohlcv_bars=AsyncMock(side_effect=[[], [], []]),
        get_latest_indicator=AsyncMock(side_effect=[RuntimeError("ind err")]),
    )
    with (
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.get_analysis_data_port",
            return_value=repo_dr,
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.get_timesfm_engine", return_value=_TfmExp
        ),
    ):
        res_dr1 = await compute_daily_range_context(db_session, "BTCUSD", as_of=now_dt, atr_h4="bad")
        assert res_dr1["session_recommendation"] in (
            "avoid_new_entry_low_room",
            "pullback_entry_allowed",
            "reduced_target",
            "full_target",
        )
    with (
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.get_analysis_data_port",
            return_value=repo_dr2,
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.get_timesfm_engine", return_value=_TfmSqz
        ),
    ):
        res_dr2 = await compute_daily_range_context(
            db_session, "EURUSD", as_of=now_dt.replace(hour=19), lookback_days=4, atr_h4=0.002
        )
        assert res_dr2["session_recommendation"] == "late_session_fresh_horizon"
        assert "error" in await compute_daily_range_context(db_session, "EURUSD", lookback_days=5)
        assert "error" in await compute_daily_range_context(db_session, "EURUSD")

    assert _extract_indicator_atr(SimpleNamespace(value_json=json.dumps({"atr": 0.0}), value=None)) is None
    with patch(
        "monika.application.analysis.calculators.daily_range_calculator.get_analysis_data_port", return_value=None
    ):
        assert await _auto_fetch_h4_atr(db_session, "EURUSD", now_dt, []) is None

    class _TfmMid:
        def __init__(self, _s: dict) -> None:
            pass

        async def get_latest_forecast(self, *_a, **_k) -> dict:
            return {"is_fallback": False, "expected_range": 0.01, "volatility_expansion_ratio": 1.0}

    d1_pullback = [{"timestamp": now_dt, "open": 1.10, "high": 1.15, "low": 1.09, "close": 1.101}] + d1_forming[1:]
    h4_no_prev_close = [
        {"timeframe": "H4", "high": 1.11, "low": 1.10, "close": None},
        {"timeframe": "H4", "high": 1.11, "low": 1.10, "close": None},
    ]
    h4_equal_hl = [{"timeframe": "H4", "high": 1.10, "low": 1.10, "close": 1.10}]
    repo_dr3 = SimpleNamespace(
        get_ohlcv_bars_window=AsyncMock(
            side_effect=[
                d1_pullback,
                h1_day,
                h4_no_prev_close,
                d1_pullback,
                h1_day,
                d1_pullback,
                h1_day,
                d1_pullback,
                h1_day,
            ]
        ),
        get_ohlcv_bars=AsyncMock(return_value=d1_forming * 2),
        get_latest_indicator=AsyncMock(side_effect=[RuntimeError("atr fail")]),
    )
    with (
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.get_analysis_data_port",
            return_value=repo_dr3,
        ),
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.get_timesfm_engine", return_value=_TfmMid
        ),
    ):
        res_pb = await compute_daily_range_context(db_session, "EURUSD", as_of=now_dt, atr_h4=0.0)
        assert res_pb["session_recommendation"] == "pullback_entry_allowed"
        res_harm = await compute_daily_range_context(
            db_session,
            "EURUSD",
            settings={"trading": {"risk": {"intraday_max_sl_adr_pct": 0.15, "intraday_tp_max_adr_pct": 0.40}}},
            as_of=now_dt,
            atr_h4=0.05,
        )
        assert res_harm["atr_harmonized"] is True
        res_sl_only = await compute_daily_range_context(
            db_session,
            "EURUSD",
            settings={"trading": {"risk": {"intraday_max_sl_adr_pct": 0.05, "intraday_tp_max_adr_pct": 0.90}}},
            as_of=now_dt,
            atr_h4=0.001,
        )
        assert res_sl_only["atr_harmonized"] is True
        res_no_harm = await compute_daily_range_context(
            db_session,
            "EURUSD",
            settings={"trading": {"risk": {"intraday_max_sl_adr_pct": 0.15, "intraday_tp_max_adr_pct": 0.90}}},
            as_of=now_dt,
            atr_h4=0.0001,
        )
        assert res_no_harm["atr_harmonized"] is False

    repo_dr_err = SimpleNamespace(
        get_ohlcv_bars_window=AsyncMock(side_effect=[None, RuntimeError("h4 boom")]),
        get_latest_indicator=AsyncMock(return_value=None),
    )
    with patch(
        "monika.application.analysis.calculators.daily_range_calculator.get_analysis_data_port",
        return_value=repo_dr_err,
    ):
        assert await _auto_fetch_h4_atr(db_session, "EURUSD", now_dt, []) is None
        assert await _auto_fetch_h4_atr(db_session, "EURUSD", now_dt, []) is None

    # Economic surprise + CESI
    assert _parse_numeric("-") is None and _parse_numeric("bad") is None
    assert (
        _parse_numeric("1.5%") == 1.5
        and _parse_numeric("10K") == 10000.0
        and _parse_numeric("2M") == 2000000.0
        and _parse_numeric("1B") == 1000000000.0
    )
    sess_spy = SimpleNamespace(commit=AsyncMock())
    with patch("monika.application.analysis.calculators.economic_surprise.get_macro_data_port", return_value=None):
        assert await compute_surprise_scores(sess_spy) == 0
        assert (await compute_cesi_index(db_session, "USD"))["trend"] == "NEUTRAL"

    events_unscored = [
        {"id": 1, "event_name": "Fed Interest Rate Decision", "actual": "-", "forecast": "5.0%"},
        {"id": 2, "event_name": "Fed Interest Rate Decision", "actual": "5.25%", "forecast": "5.00%"},
        {"id": 3, "event_name": "Core CPI MoM", "actual": "0.5%", "forecast": "0.3%"},
        {"id": 4, "event_name": "Nonfarm Payrolls", "actual": "250K", "forecast": "200K"},
        {"id": 5, "event_name": "Unemployment Rate", "actual": "4.1%", "forecast": "3.9%"},
        {"id": 6, "event_name": "ISM Manufacturing PMI", "actual": "52.0", "forecast": "50.0"},
        {"id": 7, "event_name": "GDP Growth Rate", "actual": "3.0%", "forecast": "2.4%"},
        {"id": 8, "event_name": "Other Flat Metric", "actual": "0.1", "forecast": "0.0"},
        {"id": 9, "event_name": "Small Metric", "actual": "0.15", "forecast": "0.10"},
        {"id": 10, "event_name": "Initial Jobless Claims", "actual": "250", "forecast": "210"},
        {"id": 11, "event_name": "Small Zero", "actual": "0.0", "forecast": "0.0"},
    ]
    m_es = SimpleNamespace(
        get_unscored_economic_events=AsyncMock(return_value=events_unscored),
        update_economic_surprise_score=AsyncMock(),
        get_economic_calendar=AsyncMock(
            side_effect=[
                [],
                [{"currency": "USD", "event_time": None, "surprise_score": 10.0}],
                [
                    {
                        "currency": "USD",
                        "event_time": now_dt - timedelta(days=1),
                        "impact": "HIGH",
                        "surprise_score": 30.0,
                    },
                    {"currency": "EUR", "event_time": now_dt, "impact": "HIGH", "surprise_score": 10.0},
                    {"currency": "USD", "event_time": now_dt, "impact": "UNKNOWN", "surprise_score": None},
                ],
                [
                    {
                        "currency": "USD",
                        "event_time": now_dt.replace(tzinfo=None),
                        "impact": "MEDIUM",
                        "surprise_score": 10.0,
                    }
                ],
                [{"currency": "USD", "event_time": now_dt, "impact": "LOW", "surprise_score": -25.0}],
                [{"currency": "USD", "event_time": now_dt, "impact": "LOW", "surprise_score": -8.0}],
            ]
        ),
    )
    with patch("monika.application.analysis.calculators.economic_surprise.get_macro_data_port", return_value=m_es):
        assert await compute_surprise_scores(sess_spy) >= 9 and sess_spy.commit.await_count == 1
        assert await compute_surprise_scores(SimpleNamespace()) >= 9
        assert (await compute_cesi_index(db_session, "USD"))["trend"] == "NEUTRAL"
        assert (await compute_cesi_index(db_session, "USD"))["cesi_score"] == 0.0
        assert (await compute_cesi_index(db_session, "USD"))["trend"] == "STRONG_POSITIVE_MOMENTUM"
        assert (await compute_cesi_index(db_session, "USD"))["trend"] == "MODERATE_POSITIVE"
        assert (await compute_cesi_index(db_session, "USD"))["trend"] == "STRONG_NEGATIVE_MOMENTUM"
        assert (await compute_cesi_index(db_session, "USD"))["trend"] == "MODERATE_NEGATIVE"

    # Intraday level optimizer
    assert _score_candidate(0.01, 0.01, 0.0, 2.0) == 1.0
    assert _score_candidate(0.01, 0.01, 0.01, 2.0) == 2.0
    adr_opt = {
        "adr": 0.02,
        "target_tp_min_distance": 0.005,
        "target_tp_max_distance": 0.015,
        "target_sl_max_distance": 0.004,
        "entry_allowed": True,
        "room_remaining_pct": 0.8,
    }
    repo_opt = SimpleNamespace(
        get_latest_indicator=AsyncMock(side_effect=[{"value": {"atr": 0.002}}, {"value": {"atr": "bad"}}, None]),
        get_active_smc_zones=AsyncMock(
            return_value={
                "order_blocks": [{"direction": "bull", "price_low": 1.095, "price_high": 1.096}],
                "fvg_zones": [{"direction": "bear", "gap_low": 1.110, "gap_high": 1.112}],
            }
        ),
        get_sr_zones=AsyncMock(return_value=[{"price_low": 1.094, "price_high": 1.095, "strength": 2}]),
        get_liquidity_zones=AsyncMock(return_value=[{"type": "ssl", "zone_low": 1.093, "zone_high": 1.094}]),
        get_swing_points=AsyncMock(return_value=[{"type": "low", "price": 1.092}]),
        get_ohlcv_bars_window=AsyncMock(return_value=[{"high": 1.115, "low": 1.090}]),
    )
    with (
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer.get_analysis_data_port",
            return_value=repo_opt,
        ),
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer.compute_daily_range_context",
            new=AsyncMock(side_effect=[{"error": "no adr"}, TypeError("sig"), adr_opt, adr_opt]),
        ),
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer.get_timesfm_engine",
            side_effect=[_TfmSqz, _TfmExp, RuntimeError("tfm err")],
        ),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={"sweep_detected": True, "sweep_price": 1.095, "valid_for_direction": "buy"}),
        ),
    ):
        assert "error" in await compute_optimal_levels(db_session, "EURUSD", "buy", 1.10, {})
        opt_buy = await compute_optimal_levels(
            db_session, "EURUSD", "buy", 1.10, {}, existing_sl="bad", existing_tp=1.108, trade_style="swing"
        )
        assert opt_buy["tp1"] is not None
        opt_sell = await compute_optimal_levels(
            db_session, "EURUSD", "sell", 1.10, {}, existing_sl=1.102, existing_tp="bad"
        )
        assert opt_sell["sl"] is not None

    class _TfmEmptyQ:
        def __init__(self, _s: dict) -> None:
            pass

        async def get_latest_forecast(self, *_a, **_k) -> dict:
            return {"is_fallback": False, "quantiles": {"q10": [], "q90": []}}

    repo_opt_err = SimpleNamespace(
        get_latest_indicator=AsyncMock(return_value="bad_str_row"),
        get_active_smc_zones=AsyncMock(return_value={}),
        get_sr_zones=AsyncMock(return_value=[]),
        get_liquidity_zones=AsyncMock(return_value=[]),
        get_swing_points=AsyncMock(return_value=[]),
        get_ohlcv_bars_window=AsyncMock(
            side_effect=[[{"high": 0.0, "low": 0.0}], [{"high": 0.0, "low": 0.0}], RuntimeError("bars boom")]
        ),
    )
    with (
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer.get_analysis_data_port",
            return_value=repo_opt_err,
        ),
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer.compute_daily_range_context",
            new=AsyncMock(return_value=adr_opt),
        ),
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer.get_timesfm_engine",
            side_effect=[lambda _s: None, _TfmEmptyQ],
        ),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={}),
        ),
    ):
        opt_zero = await compute_optimal_levels(
            db_session, "EURUSD", "buy", 1.10, {}, existing_sl=1.099999, existing_tp=1.05
        )
        assert opt_zero["tp1"] is not None
        opt_bad_sl = await compute_optimal_levels(
            db_session, "EURUSD", "buy", 1.10, {}, existing_sl=1.20, existing_tp=None
        )
        assert opt_bad_sl["sl"] is not None
    with (
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer.get_analysis_data_port",
            return_value=None,
        ),
        patch(
            "monika.application.analysis.calculators.intraday_level_optimizer.compute_daily_range_context",
            new=AsyncMock(return_value=adr_opt),
        ),
        patch("monika.application.analysis.calculators.intraday_level_optimizer.get_timesfm_engine", return_value=None),
        patch(
            "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
            new=AsyncMock(return_value={}),
        ),
    ):
        assert (await compute_optimal_levels(db_session, "EURUSD", "buy", 1.10, {}))["sl"] is not None

    # Liquidity sweep detector
    assert (
        await detect_liquidity_sweep(
            db_session, "EURUSD", {"trading": {"edge_strategy": {"liquidity_sweep": {"enabled": False}}}}
        )
    )["reasons"] == ["disabled_in_settings"]
    assert await _confirm_with_volume(db_session, "EURUSD", {"timestamp": now_dt, "volume": 0.0}) is True
    with patch(
        "monika.application.analysis.calculators.liquidity_sweep_detector.get_analysis_data_port", return_value=None
    ):
        assert (
            "insufficient_H4_history"
            in (await detect_liquidity_sweep(db_session, "EURUSD", {}, timeframe="H4"))["reasons"]
        )

    # Swing sweep sell & buy & H1 confirmed by SMC / Candle ChoCH / expired TTL / unconfirmed
    bars_12 = _mk_ohlcv(12, base=1.10, step=0.0, spread=0.001, start=now_dt - timedelta(hours=20))
    bars_sell_sw = bars_12 + [
        {"timestamp": now_dt - timedelta(hours=1), "high": 1.20, "low": 1.099, "close": 1.099, "volume": 200.0}
    ]
    bars_buy_sw = bars_12 + [
        {"timestamp": now_dt - timedelta(hours=1), "high": 1.100, "low": 1.000, "close": 1.101, "volume": 200.0}
    ]
    asian_ok = [{"timestamp": now_dt.replace(hour=i), "high": 1.105, "low": 1.095, "close": 1.100} for i in range(1, 6)]
    sweep_sell = {"timestamp": now_dt - timedelta(hours=3), "high": 1.110, "low": 1.102, "close": 1.104, "volume": 50.0}
    choch_sell = {"timestamp": now_dt - timedelta(hours=2), "high": 1.104, "low": 1.098, "close": 1.099, "volume": 50.0}
    unclosed_bar = {"timestamp": now_dt, "high": 1.12, "low": 1.08, "close": 1.10, "volume": 100.0}
    expired_bar = {"timestamp": now_dt - timedelta(hours=15), "high": 1.12, "low": 1.08, "close": 1.10, "volume": 100.0}
    sweep_buy = {"timestamp": now_dt - timedelta(hours=3), "high": 1.100, "low": 1.090, "close": 1.096, "volume": 200.0}

    repo_ls = SimpleNamespace(
        get_ohlcv_bars_window=AsyncMock(
            side_effect=[
                list(reversed(bars_sell_sw)),  # swing sell
                list(reversed(bars_buy_sw)),  # swing buy
                list(reversed(bars_12)),  # no swing
                asian_ok,
                [unclosed_bar, sweep_sell, choch_sell],
                _mk_ohlcv(12, vol=100.0),  # H1 Candle ChoCH + low vol
                asian_ok,
                [expired_bar],  # expired TTL
                asian_ok,
                [sweep_buy],
                [],  # H1 buy SMC confirmed
            ]
        ),
        get_active_smc_zones=AsyncMock(side_effect=[{}, {"order_blocks": [{"id": 1}]}]),
    )
    with patch(
        "monika.application.analysis.calculators.liquidity_sweep_detector.get_analysis_data_port", return_value=repo_ls
    ):
        assert (await detect_liquidity_sweep(db_session, "EURUSD", {}, as_of=now_dt, mode="swing_sweep"))[
            "sweep_direction"
        ] == "sell_side"
        assert (await detect_liquidity_sweep(db_session, "EURUSD", {}, as_of=now_dt, mode="swing_sweep"))[
            "sweep_direction"
        ] == "buy_side"
        assert (
            "no_swing_sweep_detected"
            in (await detect_liquidity_sweep(db_session, "EURUSD", {}, as_of=now_dt, mode="swing_sweep"))["reasons"]
        )
        res_h1_sell = await detect_liquidity_sweep(db_session, "EURUSD", {}, as_of=now_dt)
        assert res_h1_sell["structure_confirmed"] is True and res_h1_sell["volume_confirmed"] is False
        res_exp = await detect_liquidity_sweep(db_session, "EURUSD", {}, as_of=now_dt)
        assert any("expired" in r for r in res_exp["reasons"])
        res_h1_smc = await detect_liquidity_sweep(db_session, "EURUSD", {}, as_of=now_dt)
        assert res_h1_smc["confirming_structure"] == "Order Block"

    # Cover overnight & daytime session-window branches, empty post_bars, naive as_of, no sweep, buy ChoCH, Asian rejection
    asian_night_cfg = {
        "trading": {"edge_strategy": {"liquidity_sweep": {"asian_session": {"start_hour_utc": 22, "end_hour_utc": 6}}}}
    }
    asian_night_cfg = {
        "trading": {"edge_strategy": {"liquidity_sweep": {"asian_session_start_utc": 22, "asian_session_end_utc": 6}}}
    }
    asian_day_cfg = {
        "trading": {"edge_strategy": {"liquidity_sweep": {"asian_session_start_utc": 2, "asian_session_end_utc": 8}}}
    }
    no_sw_bar = {"timestamp": now_dt - timedelta(hours=2), "high": 1.104, "low": 1.096, "close": 1.100, "volume": 100.0}
    break_below = {
        "timestamp": now_dt - timedelta(hours=3),
        "high": 1.104,
        "low": 1.090,
        "close": 1.090,
        "volume": 100.0,
    }
    sweep_buy_sw = {
        "timestamp": now_dt - timedelta(hours=3),
        "high": 1.100,
        "low": 1.090,
        "close": 1.096,
        "volume": 200.0,
    }
    choch_buy = {"timestamp": now_dt - timedelta(hours=2), "high": 1.104, "low": 1.098, "close": 1.103, "volume": 200.0}
    sweep_sell_0030 = {**sweep_sell, "timestamp": now_dt.replace(hour=0, minute=0) - timedelta(hours=3)}
    hold_bar_0030 = {
        "timestamp": now_dt.replace(hour=0, minute=0) - timedelta(hours=2),
        "high": 1.104,
        "low": 1.103,
        "close": 1.103,
        "volume": 100.0,
    }
    repo_ls2 = SimpleNamespace(
        get_ohlcv_bars_window=AsyncMock(
            side_effect=[
                asian_ok,
                [],  # empty post_bars @ 02:00 overnight
                asian_ok,
                [break_below, no_sw_bar],  # no sweep @ 14:00 overnight
                asian_ok,
                [sweep_buy_sw, choch_buy],
                _mk_ohlcv(12, vol=100.0),  # buy Candle ChoCH @ 23:00 overnight
                asian_ok,
                [sweep_sell_0030, hold_bar_0030],
                _mk_ohlcv(12, vol=100.0),  # sell Asian Rejection @ 00:30 naive (hits line 170 + 237!)
                asian_ok,
                asian_ok,  # @ 03:00 inside day session
            ]
        ),
        get_active_smc_zones=AsyncMock(return_value={}),
    )
    with patch(
        "monika.application.analysis.calculators.liquidity_sweep_detector.get_analysis_data_port", return_value=repo_ls2
    ):
        assert (
            "no_post_session_bars_yet"
            in (await detect_liquidity_sweep(db_session, "EURUSD", asian_night_cfg, as_of=now_dt.replace(hour=2)))[
                "reasons"
            ]
        )
        assert (
            "no_confirmed_sweep_this_session"
            in (await detect_liquidity_sweep(db_session, "EURUSD", asian_night_cfg, as_of=now_dt.replace(hour=14)))[
                "reasons"
            ]
        )
        res_b_choch = await detect_liquidity_sweep(db_session, "EURUSD", asian_night_cfg, as_of=now_dt.replace(hour=23))
        assert res_b_choch["confirming_structure"] == "Candle ChoCH (Close Above Sweep High)"
        res_s_rej = await detect_liquidity_sweep(
            db_session, "EURUSD", asian_day_cfg, as_of=now_dt.replace(hour=0, minute=30, tzinfo=None)
        )
        assert res_s_rej["structure_confirmed"] is False
        assert res_s_rej["confirming_structure"] is None
        assert "sweep_unconfirmed_awaiting_choch" in res_s_rej["reasons"]
        await detect_liquidity_sweep(db_session, "EURUSD", {}, as_of=now_dt.replace(hour=3))

    # Volume profile + Anchored VWAP
    assert (
        await compute_volume_profile(
            db_session, "EURUSD", {"trading": {"edge_strategy": {"volume_profile": {"enabled": False}}}}
        )
    )["error"] == "disabled_in_settings"
    with patch("monika.application.analysis.calculators.volume_profile.get_analysis_data_port", return_value=None):
        assert (await compute_volume_profile(db_session, "EURUSD"))["error"] == "insufficient_data"
        assert (
            await compute_anchored_vwap(
                db_session, "EURUSD", as_of=now_dt, anchor_mode="custom", anchor_timestamp=now_dt
            )
        )["error"] == "insufficient_data"

    bars_vp = _mk_ohlcv(24, base=1.10, step=0.001, spread=0.002, start=now_dt - timedelta(hours=24))
    bars_vp[5]["volume"] = 5000.0
    bars_flat_vp = [{"timestamp": now_dt, "high": 1.10, "low": 1.10, "close": 1.10, "volume": 1.0}] * 20
    bars_m15_zero = [
        {"timestamp": now_dt - timedelta(minutes=15), "high": 1.11, "low": 1.10, "close": 1.105, "volume": 0.0}
    ]
    repo_vp = SimpleNamespace(
        get_ohlcv_bars_window=AsyncMock(side_effect=[list(reversed(bars_vp)), list(reversed(bars_flat_vp))]),
        get_ohlcv_bars=AsyncMock(
            side_effect=[
                bars_vp,  # daily weighted
                [],
                bars_m15_zero,  # H1 empty -> M15 zero volume fallback
                bars_vp,
                bars_vp,  # weekly_low
                bars_vp,
                bars_vp,  # weekly_high
                bars_vp,  # swing_low -> bad price
            ]
        ),
        get_latest_swing_point=AsyncMock(return_value={"timestamp": now_dt - timedelta(hours=2), "price": "bad"}),
    )
    with patch("monika.application.analysis.calculators.volume_profile.get_analysis_data_port", return_value=repo_vp):
        vp_ok = await compute_volume_profile(db_session, "EURUSD", as_of=now_dt)
        assert vp_ok["poc"] > 0
        assert (await compute_volume_profile(db_session, "EURUSD", as_of=now_dt))["error"] == "degenerate_range"
        assert (await compute_anchored_vwap(db_session, "EURUSD", as_of=now_dt, anchor_mode="daily"))[
            "method"
        ] == "tick_volume_weighted"
        assert (await compute_anchored_vwap(db_session, "EURUSD", as_of=now_dt, anchor_mode="session"))[
            "method"
        ] == "unweighted_fallback_no_volume"
        assert (await compute_anchored_vwap(db_session, "EURUSD", as_of=now_dt, anchor_mode="weekly_low"))["avwap"] > 0
        assert (await compute_anchored_vwap(db_session, "EURUSD", as_of=now_dt, anchor_mode="weekly_high"))["avwap"] > 0
        assert (await compute_anchored_vwap(db_session, "EURUSD", as_of=now_dt, anchor_mode="swing_low"))[
            "anchor"
        ] == "swing_low"

    # Volume profile low-side expansion (lo_i -= 1) + LVN + empty weekly & None swing_low anchors
    bars_vp_top = _mk_ohlcv(24, base=1.10, step=0.002, spread=0.001, start=now_dt - timedelta(hours=24))
    for k in range(len(bars_vp_top)):
        bars_vp_top[k]["volume"] = 0.0
    for k in range(-9, -2):
        bars_vp_top[k]["volume"] = 200.0
    bars_vp_top[0]["volume"] = 300.0
    bars_vp_top[-1]["volume"] = 350.0
    repo_vp2 = SimpleNamespace(
        get_ohlcv_bars_window=AsyncMock(return_value=list(reversed(bars_vp_top))),
        get_ohlcv_bars=AsyncMock(side_effect=[[], bars_vp, bars_vp]),
        get_latest_swing_point=AsyncMock(return_value=None),
    )
    with patch("monika.application.analysis.calculators.volume_profile.get_analysis_data_port", return_value=repo_vp2):
        vp_top = await compute_volume_profile(db_session, "EURUSD", as_of=now_dt)
        assert len(vp_top["lvn_levels"]) >= 1
        assert (await compute_anchored_vwap(db_session, "EURUSD", as_of=now_dt, anchor_mode="weekly_low"))[
            "anchor"
        ] == "week_open"
        assert (await compute_anchored_vwap(db_session, "EURUSD", as_of=now_dt, anchor_mode="swing_low"))["avwap"] > 0
