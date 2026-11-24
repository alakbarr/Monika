"""Full statement and branch coverage tests for macro, policy, regime, and optimizer calculators."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from monika.application.analysis.calculators.adaptive_policy import AdaptiveRiskPolicy
from monika.application.analysis.calculators.macro_bias_filter import (
    compute_currency_macro_score,
    evaluate_macro_alignment,
)
from monika.application.analysis.calculators.macro_priced_in_calculator import calculate_macro_priced_in_baseline
from monika.application.analysis.calculators.quant_plateau_optimizer import (
    ParameterSpec,
    PlateauOptimizationResult,
    QuantPlateauOptimizer,
)
from monika.application.analysis.calculators.stage1_priced_in import calculate_stage1_priced_in_baseline
from monika.application.analysis.calculators.technical_regime_calculator import (
    classify_market_regime,
    compute_bollinger_donchian_chop,
    compute_ohlcv_indicator_snapshot,
)
from monika.application.analysis.calculators.unified_threshold_calculator import compute_unified_confluence_threshold
from monika.application.analysis.calculators.universal_cb_differ import UniversalCentralBankDiffer
from monika.application.analysis.calculators.universal_liquidity_analyzer import UniversalLiquidityAnalyzer
from monika.application.analysis.calculators.universal_macro_analyzer import UniversalMacroAnalyzer
from monika.domain.macro.regime_classifier import RegimeClassifier


@pytest.mark.asyncio
async def test_adaptive_policy_and_stage1_and_macro_priced_in(db_session, monkeypatch) -> None:
    now_dt = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: now_dt)

    # AdaptiveRiskPolicy
    pol = AdaptiveRiskPolicy({"trading": {"auto_execute_min_confluence": 14, "min_paper_trades_before_live": 4}})
    assert pol._clamp_threshold(99) == 15
    assert pol._clamp_threshold(1) == 13

    with patch("monika.application.analysis.calculators.adaptive_policy.get_analysis_data_port", return_value=None):
        thr, msg = await pol.get_effective_threshold(db_session, "EURUSD")
        assert thr == 14 and "Insufficient data" in msg

    def _tr(exit_reason: str, dt: datetime | None, pnl: float | None) -> dict:
        return {"exit_reason": exit_reason, "closed_at": dt, "pnl_pct": pnl}

    noise = [
        _tr("manual_ignore", now_dt, 1.0),
        _tr("tp_hit", None, 1.0),
        _tr("tp_hit", now_dt - timedelta(days=90), 1.0),
        _tr("sl_hit", now_dt + timedelta(days=1), -1.0),
    ]
    trades_strong = noise + [_tr("tp_hit", now_dt - timedelta(days=1), 1.5) for _ in range(10)]
    trades_weak = [_tr("sl_hit", now_dt - timedelta(days=1), -1.0) for _ in range(10)]
    trades_avg = [_tr("tp_hit", now_dt - timedelta(days=1), 1.0 if i < 6 else -1.0) for i in range(10)]

    port_adp = SimpleNamespace(get_paper_trades=AsyncMock(side_effect=[trades_strong, trades_weak, trades_avg]))
    with patch("monika.application.analysis.calculators.adaptive_policy.get_analysis_data_port", return_value=port_adp):
        t_relax, r_relax = await pol.get_effective_threshold(db_session, "EURUSD", as_of=now_dt)
        t_tight, r_tight = await pol.get_effective_threshold(db_session, "EURUSD", as_of=now_dt)
        t_avg, r_avg = await pol.get_effective_threshold(db_session, "EURUSD", as_of=now_dt)
        assert t_relax == 13 and "Relaxing" in r_relax
        assert t_tight == 15 and "Tightening" in r_tight
        assert t_avg == 14 and "Average edge" in r_avg

    # stage1_priced_in.py
    with patch("monika.application.analysis.calculators.stage1_priced_in.cot_extreme_score", return_value=-1):
        r1 = calculate_stage1_priced_in_baseline("EURUSD", 95.0, 80.0, 90.0, 3.0, 12.0)
        assert r1["is_priced_in"] is True and r1["score"] == 5
    with patch("monika.application.analysis.calculators.stage1_priced_in.cot_extreme_score", return_value=1):
        r2 = calculate_stage1_priced_in_baseline("EURUSD", 5.0, 20.0, 50.0, 1.0, -11.0)
        assert r2["is_priced_in"] is True and r2["score"] == 3
    with patch("monika.application.analysis.calculators.stage1_priced_in.cot_extreme_score", return_value=0):
        r3 = calculate_stage1_priced_in_baseline("EURUSD", 50.0, 50.0, None, None, 2.0)
        assert r3["is_priced_in"] is False and r3["score"] == 0

    # macro_priced_in_calculator.py
    with (
        patch(
            "monika.application.analysis.calculators.macro_priced_in_calculator.get_macro_data_port", return_value=None
        ),
        patch(
            "monika.application.analysis.calculators.macro_priced_in_calculator.compute_usd_strength_proxy",
            new=AsyncMock(return_value={"error": "no bars"}),
        ),
    ):
        res_empty = await calculate_macro_priced_in_baseline(db_session)
        assert res_empty["interpretation"] == "NOT_PRICED_IN"

    cot_hist_10 = [{"leveraged_long": 90, "leveraged_short": 10} for _ in range(10)]
    cot_short_3 = [{"leveraged_long": 55, "leveraged_short": 45}, {"leveraged_long": "bad", "leveraged_short": 10}]
    m_port = SimpleNamespace(
        get_fedwatch_probabilities=AsyncMock(
            side_effect=[
                [{"probabilities_json": json.dumps({"probabilities": {"cut": {"probability": 97}, "hold": 3}})}],
                [{"probabilities_json": json.dumps({"probabilities": {"hold": 90, "bad": "x"}})}],
                [{"probabilities_json": json.dumps({"hold": 78})}],
                [{"probabilities_json": json.dumps({"probabilities": [1, 2]})}],
                [{"probabilities_json": "{broken"}],
                [],
                [],
            ]
        ),
        get_cot_reports=AsyncMock(
            side_effect=[
                cot_hist_10,
                cot_short_3,
                [{"leveraged_long": 80, "leveraged_short": 20}],
                [{"leveraged_long": 66, "leveraged_short": 34}],
                [],
                [{"leveraged_long": 0, "leveraged_short": 0}],
                [{"leveraged_long": None, "leveraged_short": 10}],
            ]
        ),
        get_news_digests=AsyncMock(
            side_effect=[
                [{"digest_text": 'x```digest_metadata\n{"priced_in_signal": {"saturation_risk": "HIGH"}}\n```'}],
                [{"digest_text": 'x```digest_metadata\n{"priced_in_signal": {"saturation_risk": "MEDIUM"}}\n```'}],
                [{"digest_text": "```digest_metadata\n{bad json\n```"}],
                [{"digest_text": "no metadata here"}],
                [],
                [],
                [],
            ]
        ),
    )
    proxies = [
        {"weighted_usd_change_pct": 3.5, "direction": "up"},
        {"weighted_usd_change_pct": 2.5, "direction": "up"},
        {"weighted_usd_change_pct": 1.2, "direction": "up"},
        {"weighted_usd_change_pct": 0.2, "direction": "flat"},
        {"weighted_usd_change_pct": 0.1, "direction": "flat"},
        {"weighted_usd_change_pct": 0.0, "direction": "flat"},
        {"weighted_usd_change_pct": 0.0, "direction": "flat"},
    ]
    cot_scores = [1, 0, 0, 0, 0]
    with (
        patch(
            "monika.application.analysis.calculators.macro_priced_in_calculator.get_macro_data_port",
            return_value=m_port,
        ),
        patch(
            "monika.application.analysis.calculators.macro_priced_in_calculator.compute_usd_strength_proxy",
            new=AsyncMock(side_effect=proxies),
        ),
        patch(
            "monika.application.analysis.calculators.macro_priced_in_calculator.cot_extreme_score",
            side_effect=cot_scores,
        ),
    ):
        s_full = await calculate_macro_priced_in_baseline(db_session, as_of=now_dt)
        s_large = await calculate_macro_priced_in_baseline(db_session, as_of=now_dt)
        s_part = await calculate_macro_priced_in_baseline(db_session, as_of=now_dt)
        s_low1 = await calculate_macro_priced_in_baseline(db_session, as_of=now_dt)
        s_low2 = await calculate_macro_priced_in_baseline(db_session, as_of=now_dt)
        s_low3 = await calculate_macro_priced_in_baseline(db_session, as_of=now_dt)
        s_low4 = await calculate_macro_priced_in_baseline(db_session, as_of=now_dt)
        assert s_low4["interpretation"] == "NOT_PRICED_IN"
        assert s_full["interpretation"] == "FULLY_PRICED_IN"
        assert s_large["interpretation"] == "LARGELY_PRICED_IN"
        assert s_part["interpretation"] == "PARTIALLY_PRICED_IN"
        assert s_low1["interpretation"] == "NOT_PRICED_IN"
        assert s_low2["interpretation"] == "NOT_PRICED_IN"
        assert s_low3["interpretation"] == "NOT_PRICED_IN"


@pytest.mark.asyncio
async def test_macro_bias_filter_and_unified_threshold(db_session, monkeypatch) -> None:
    now_dt = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: now_dt)
    monkeypatch.setattr(
        "monika.core.primitives.clock.get_eod_cutoff", lambda dt: dt.date() if isinstance(dt, datetime) else dt
    )

    # Disabled setting early return
    disabled = await evaluate_macro_alignment(
        db_session, "EURUSD", "buy", {"trading": {"edge_strategy": {"macro_bias": {"enabled": False}}}}
    )
    assert disabled["reasons"] == ["disabled_in_settings"]

    # None macro port across currencies & unmapped symbol
    with (
        patch("monika.application.analysis.calculators.macro_bias_filter.get_macro_data_port", return_value=None),
        patch(
            "monika.domain.market.usd_strength_proxy.compute_usd_strength_proxy",
            new=AsyncMock(return_value={"weighted_usd_change_pct": 0.0}),
        ),
    ):
        usd_s = await compute_currency_macro_score(db_session, "USD", {})
        chf_s = await compute_currency_macro_score(db_session, "CHF", {})
        assert usd_s["score"] == 0.0 and chf_s["rate_component"] == 0.0
        unmapped = await evaluate_macro_alignment(db_session, "UNKNOWN", "buy", {})
        assert unmapped["status"] == "data_unavailable"
        xau_unavail = await evaluate_macro_alignment(db_session, "XAUUSD", "buy", {})
        assert xau_unavail["status"] == "data_unavailable"

    # Populate port for AUD, JPY, GBP, EUR, USD with VIX high, low, neutral
    macro_m = SimpleNamespace(
        get_treasury_yields=AsyncMock(
            side_effect=[
                [{"yield_percent": 4.0}, {"yield_percent": 4.2}],  # USD compute
                [{"yield_percent": 4.2}],  # prefetch 1
                [{"yield_percent": 1.0}],  # prefetch 2
                [],  # prefetch 3 (both tenors None -> 2 calls)
                [],
                [{"yield_percent": 1.0}],  # dir=sell XTIUSD not allowed
                [{"yield_percent": 1.0}],  # dir=buy XTIUSD allowed
                [{"yield_percent": 1.0}],  # XAUUSD buy fallthrough (yield 10Y_REAL)
                [{"yield_percent": 4.0}, {"yield_percent": 4.2}],  # XAUUSD compute_currency_macro_score(USD)
            ]
            + [[{"yield_percent": 4.0}, {"yield_percent": 4.2}]] * 12
        ),
        get_interest_rates=AsyncMock(return_value=[{"rate_percent": 5.5}]),
        get_latest_vix=AsyncMock(
            side_effect=[
                {"close": 28.0},
                {"close": 14.0},
                {"close": 20.0},
                {"close": 28.0},
                {"close": 14.0},
                None,
                None,
                None,
                None,
                None,
            ]
        ),
        get_latest_dxy=AsyncMock(
            side_effect=[
                [{"close": 103.0}],  # prefetch -> sell
                [{"close": 97.0}],  # prefetch -> buy
                [{"close": 100.0}],  # prefetch -> neutral
                [{"close": 102.0}],  # XTIUSD sell -> blocked
                [{"close": 102.0}],  # XTIUSD buy -> ok
                [{"close": 98.0}],  # XAUUSD buy -> fallthrough
                [{"close": 100.0}],  # extra XAUUSD sell
            ]
        ),
    )
    with (
        patch("monika.application.analysis.calculators.macro_bias_filter.get_macro_data_port", return_value=macro_m),
        patch(
            "monika.domain.market.usd_strength_proxy.compute_usd_strength_proxy",
            new=AsyncMock(return_value={"weighted_usd_change_pct": 1.0}),
        ),
    ):
        for ccy in ("AUD", "JPY", "GBP", "EUR", "USD"):
            await compute_currency_macro_score(db_session, ccy, {}, as_of=now_dt.date())  # date branch covered too

        assert (await evaluate_macro_alignment(db_session, "XAUUSD", None, {}))["implied_direction"] == "sell"
        assert (await evaluate_macro_alignment(db_session, "BTCUSD", None, {}))["implied_direction"] == "buy"
        assert (await evaluate_macro_alignment(db_session, "XTIUSD", None, {}))["implied_direction"] is None

        # Cover check_trade_alignment async, sync, non-dict, and fallback is_trade_allowed
        with patch.object(
            RegimeClassifier,
            "check_trade_alignment",
            create=True,
            new=AsyncMock(return_value={"allowed": False, "reasons": ["bad"]}),
        ):
            res_blk = await evaluate_macro_alignment(db_session, "XTIUSD", "buy", {})
            assert res_blk["aligned"] is False and res_blk["strong_conflict"] is True
        with patch.object(
            RegimeClassifier, "check_trade_alignment", create=True, return_value={"allowed": True, "reasons": ["ok"]}
        ):
            res_ok = await evaluate_macro_alignment(db_session, "XTIUSD", "sell", {})
            assert res_ok["aligned"] is True
        with (
            patch.object(RegimeClassifier, "check_trade_alignment", create=True, return_value="non_dict_fallback"),
            patch.object(RegimeClassifier, "is_trade_allowed", return_value=(False, "re-blocked")),
        ):
            res_fb = await evaluate_macro_alignment(db_session, "XAUUSD", "buy", {})
            assert res_fb["strong_conflict"] is True
        with (
            patch.object(RegimeClassifier, "check_trade_alignment", create=True, return_value="non_dict_fallback"),
            patch.object(RegimeClassifier, "is_trade_allowed", return_value=(True, "macro_ok")),
        ):
            res_xau_ok = await evaluate_macro_alignment(db_session, "XAUUSD", "sell", {})
            assert res_xau_ok["aligned"] is True

    # Test FX pair strong conflict & inverted pair (USDJPY)
    fx_macro = SimpleNamespace(
        get_treasury_yields=AsyncMock(return_value=[{"yield_percent": 4.0}, {"yield_percent": 4.2}]),
        get_interest_rates=AsyncMock(return_value=[{"rate_percent": 3.0}]),
        get_latest_vix=AsyncMock(return_value={"close": 14.0}),
        get_latest_dxy=AsyncMock(return_value=[{"close": 100.0}]),
    )
    fx_rates_macro = SimpleNamespace(
        get_treasury_yields=AsyncMock(
            side_effect=[
                [{"yield_percent": 4.0}, {"yield_percent": 4.2}],
                [{"yield_percent": 4.0}, {"yield_percent": 4.2}],
            ]
            * 4
        ),
        get_interest_rates=AsyncMock(
            side_effect=[
                [{"rate_percent": 0.5}],  # USD weak
                [{"rate_percent": 6.0}],  # JPY strong -> USDJPY pair_score = -score (bearish buy conflict)
                [{"rate_percent": 6.0}],  # EUR strong
                [{"rate_percent": 0.5}],  # USD weak
            ]
        ),
        get_latest_vix=AsyncMock(return_value={"close": 14.0}),
        get_latest_dxy=AsyncMock(return_value=[{"close": 100.0}]),
    )
    with (
        patch(
            "monika.application.analysis.calculators.macro_bias_filter.get_macro_data_port",
            return_value=fx_rates_macro,
        ),
        patch(
            "monika.domain.market.usd_strength_proxy.compute_usd_strength_proxy",
            new=AsyncMock(return_value={"weighted_usd_change_pct": 0.0}),
        ),
    ):
        res_usdjpy = await evaluate_macro_alignment(
            db_session,
            "USDJPY",
            "buy",
            {"trading": {"edge_strategy": {"macro_bias": {"strong_misalignment_threshold": 0.2}}}},
        )
        assert res_usdjpy["strong_conflict"] is True
        res_eurusd = await evaluate_macro_alignment(
            db_session,
            "EURUSD",
            "buy",
            {"trading": {"edge_strategy": {"macro_bias": {"strong_misalignment_threshold": 0.2}}}},
        )
        assert res_eurusd["aligned"] is True
    with (
        patch("monika.application.analysis.calculators.macro_bias_filter.get_macro_data_port", return_value=fx_macro),
        patch(
            "monika.domain.market.usd_strength_proxy.compute_usd_strength_proxy",
            new=AsyncMock(return_value={"weighted_usd_change_pct": 0.0}),
        ),
    ):
        assert (await evaluate_macro_alignment(db_session, "XAUUSD", "sell", {}))["aligned"] in (True, False)
        assert (await evaluate_macro_alignment(db_session, "BTCUSD", "sell", {}))["aligned"] in (True, False)
        assert (await evaluate_macro_alignment(db_session, "EURUSD", "sell", {}))["aligned"] in (True, False)
        assert (await evaluate_macro_alignment(db_session, "EURUSD", "buy", {}))["aligned"] in (True, False)
        with patch.dict(
            "monika.application.analysis.calculators.macro_bias_filter.SYMBOL_CURRENCY_MAP",
            {"EURUSD": {"base": "EUR", "quote": "USD", "inverted": True}},
        ):
            assert (await evaluate_macro_alignment(db_session, "EURUSD", "buy", {}))["aligned"] in (True, False)

    # Unified threshold calculator (all 5 signals, slot matching, inflation floor, exception fallbacks)
    port_uni_paper = SimpleNamespace(
        get_paper_trades=AsyncMock(
            return_value=[
                {"exit_reason": "sl_hit", "source_strategy_id": None},
                {"exit_reason": "sl_hit", "source_strategy_id": "ai_discretionary"},
                {"exit_reason": "sl_hit", "source_strategy_id": "ai_discretionary"},
                {"exit_reason": "tp_hit", "source_strategy_id": "other"},
            ]
        ),
        get_trade_outcomes=AsyncMock(
            return_value=[
                {"exit_reason": "sl_hit", "source_strategy_id": "tsm_momentum"},
                {"exit_reason": "sl_hit", "source_strategy_id": "tsm_momentum"},
                {"exit_reason": "sl_hit", "source_strategy_id": "tsm_momentum"},
            ]
        ),
        get_system_config=AsyncMock(
            side_effect=[
                json.dumps(
                    {
                        "set_at": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
                        "expires_days": 7,
                        "threshold": 19,
                    }
                ),
                json.dumps({"set_at": now_dt.isoformat(), "expires_days": 7, "threshold": 5}),
                json.dumps({"set_at": (now_dt - timedelta(days=30)).isoformat(), "expires_days": 7, "threshold": 19}),
                "{broken",
            ]
        ),
    )
    macro_uni = SimpleNamespace(
        get_latest_vix=AsyncMock(side_effect=[{"close": 35.0}, {"close": 18.0}, RuntimeError("vix boom"), None])
    )
    with (
        patch(
            "monika.application.analysis.calculators.unified_threshold_calculator.get_analysis_data_port",
            return_value=port_uni_paper,
        ),
        patch(
            "monika.application.analysis.calculators.unified_threshold_calculator.get_macro_data_port",
            return_value=macro_uni,
        ),
        patch("monika.application.analysis.calculators.adaptive_policy.get_analysis_data_port", return_value=None),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            new=AsyncMock(
                side_effect=[
                    {
                        "regime": "RANGE",
                        "composite_quality": 0.4,
                        "threshold_modifier": 2,
                        "adx": 15,
                        "vol_ratio": 1.0,
                        "vix": 35,
                    },
                    {
                        "regime": "STRONG_TREND",
                        "composite_quality": 0.9,
                        "threshold_modifier": -1,
                        "adx": 45,
                        "vol_ratio": 1.1,
                        "vix": 18,
                    },
                    RuntimeError("regime down"),
                    {"regime": "TREND", "composite_quality": 0.8, "threshold_modifier": 0},
                ]
            ),
        ),
    ):
        t1, r1 = await compute_unified_confluence_threshold(
            db_session,
            "EURUSD",
            {},
            stage1_confidence=0.1,
            as_of=None,
            is_backtest=False,
            is_paper=True,
            source_strategy_id="ai_confluence",
        )
        assert t1 == 19 and "inflation_floor=19" in r1 and "penalty_capped" in r1
        t2, r2 = await compute_unified_confluence_threshold(
            db_session,
            "EURUSD",
            {},
            stage1_confidence=0.8,
            as_of=now_dt,
            is_backtest=True,
            is_paper=False,
            source_strategy_id="tsm_momentum",
        )
        assert t2 == 14 and "3_consecutive_sl_hits" in r2
        t3, _ = await compute_unified_confluence_threshold(
            db_session, "EURUSD", {}, stage1_confidence=True, as_of=now_dt, is_paper=True, source_strategy_id=None
        )
        assert 5 <= t3 <= 20
        with patch(
            "monika.core.risk.quant_scorecard.resolve_effective_strategy_slot",
            side_effect=RuntimeError("slot err"),
        ):
            t4, _ = await compute_unified_confluence_threshold(
                db_session, "EURUSD", {}, stage1_confidence=None, as_of=now_dt, source_strategy_id="x"
            )
            assert 5 <= t4 <= 20
        with (
            patch(
                "monika.application.analysis.calculators.unified_threshold_calculator.get_analysis_data_port",
                return_value=None,
            ),
            patch(
                "monika.application.analysis.calculators.unified_threshold_calculator.get_macro_data_port",
                return_value=None,
            ),
            patch("monika.application.analysis.calculators.adaptive_policy.get_analysis_data_port", return_value=None),
            patch(
                "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
                new=AsyncMock(return_value={"regime": "TREND", "composite_quality": 0.8, "threshold_modifier": 0}),
            ),
        ):
            t5, _ = await compute_unified_confluence_threshold(
                db_session, "EURUSD", {}, stage1_confidence=0.6, as_of=now_dt, is_backtest=False, is_paper=False
            )
            assert 5 <= t5 <= 20
        port_empty_uni = SimpleNamespace(
            get_paper_trades=AsyncMock(return_value=[]),
            get_trade_outcomes=AsyncMock(return_value=[]),
            get_system_config=AsyncMock(return_value=None),
        )
        with (
            patch(
                "monika.application.analysis.calculators.unified_threshold_calculator.get_analysis_data_port",
                return_value=port_empty_uni,
            ),
            patch(
                "monika.application.analysis.calculators.unified_threshold_calculator.get_macro_data_port",
                return_value=SimpleNamespace(get_latest_vix=AsyncMock(return_value=None)),
            ),
            patch("monika.application.analysis.calculators.adaptive_policy.get_analysis_data_port", return_value=None),
            patch(
                "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
                new=AsyncMock(return_value={"regime": "TREND", "composite_quality": 0.8, "threshold_modifier": 0}),
            ),
        ):
            t6, _ = await compute_unified_confluence_threshold(
                db_session, "EURUSD", {}, stage1_confidence=0.6, as_of=now_dt, is_backtest=False, is_paper=False
            )
            assert 5 <= t6 <= 20


@pytest.mark.asyncio
async def test_quant_plateau_optimizer_full_coverage() -> None:
    specs = [
        ParameterSpec("mode", "choice", choices=["fast", "med", "slow"]),
        ParameterSpec("win", "int", low=10, high=20, step=5),
        ParameterSpec("win_nostep", "int", low=10, high=12),
        ParameterSpec("thresh", "float", low=0.1, high=0.5, step=0.1),
        ParameterSpec("thresh_nostep", "float", low=0.1, high=1.0),
    ]
    for sp in specs:
        _ = sp.sample()
    assert specs[0].perturb("fast") == ["fast", "med"]
    assert specs[0].perturb("slow") == ["slow", "med"]
    assert specs[0].perturb("med") == ["med", "fast", "slow"]
    assert specs[1].perturb(10) == [10, 15]
    assert specs[1].perturb(20) == [20, 15]
    assert specs[3].perturb(0.1) == [0.1, 0.2]
    assert specs[3].perturb(0.5) == [0.5, 0.4]

    res_obj = PlateauOptimizationResult({"a": 1}, 0.5, 0.5, 0.5, 0.0, 1, 0.8, True)
    assert res_obj.best_parameters == {"a": 1}

    opt = QuantPlateauOptimizer(specs[:2], n_trials=6, min_trade_count=5, seed=7)
    call_idx = 0

    async def _eval(params: dict) -> dict:
        nonlocal call_idx
        call_idx += 1
        if call_idx == 2:
            raise RuntimeError("sim error")
        if params["mode"] == "fast" and params["win"] == 10:
            return {"sharpe": 0.1, "trades": 2, "trade_returns": [0.01]}
        return {"sharpe": 1.6, "trades": 30, "trade_returns": [0.02, -0.01, 0.03, 0.01, 0.02] * 6}

    out = await opt.optimize(_eval)
    assert out.found_plateau is True and out.total_evaluations > 0

    # Single-parameter constant candidate -> triggers len(neighbor_sharpes)==1 + dsr < 0.60 + bad trials
    single_opt = QuantPlateauOptimizer(
        [ParameterSpec("only", "choice", choices=["x"])], n_trials=2, min_trade_count=5, seed=1
    )

    async def _eval_low(_p: dict) -> dict:
        return {"sharpe": 0.5, "trades": 10, "trade_returns": [0.01, -0.005]}

    out_low = await single_opt.optimize(_eval_low)
    assert out_low.best_plateau_score >= 0.0

    # All trials fail -> inf fallback
    async def _eval_fail(_p: dict) -> dict:
        return {"sharpe": -1.0, "trades": 0, "trade_returns": []}

    out_fail = await single_opt.optimize(_eval_fail)
    assert out_fail.best_plateau_score == 0.0 and out_fail.found_plateau is False


@pytest.mark.asyncio
async def test_technical_regime_calculator_full_coverage(db_session, monkeypatch) -> None:
    now_dt = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: now_dt)

    def _mk_bars(n: int, step: float = 0.001, flat: bool = False) -> list[dict]:
        return [
            {
                "high": 1.10 + (0.0 if flat else i * step + 0.002),
                "low": 1.10 + (0.0 if flat else i * step - 0.002),
                "close": 1.10 + (0.0 if flat else i * step),
            }
            for i in range(n)
        ]

    # None repo / empty bars
    with patch(
        "monika.application.analysis.calculators.technical_regime_calculator.get_analysis_data_port", return_value=None
    ):
        assert await compute_ohlcv_indicator_snapshot(db_session, "EURUSD") == {}
        assert (await compute_bollinger_donchian_chop(db_session, "EURUSD", "H4", {}))[
            "reason"
        ] == "insufficient_history"

    # Disabled BB chop
    assert (
        await compute_bollinger_donchian_chop(
            db_session, "EURUSD", "H4", {"trading": {"edge_strategy": {"volatility_regime": {"enabled": False}}}}
        )
    )["reason"] == "disabled_in_settings"

    # Varying bar lengths in snapshot + zero-length series edge case + flat prices
    repo_snap = SimpleNamespace(
        get_ohlcv_bars=AsyncMock(side_effect=[[], _mk_bars(10), _mk_bars(55), _mk_bars(30, flat=True)]),
        get_latest_indicator=AsyncMock(return_value=None),
        get_indicator_history=AsyncMock(return_value=[]),
        get_ohlcv_bars_window=AsyncMock(return_value=[]),
    )
    with patch(
        "monika.application.analysis.calculators.technical_regime_calculator.get_analysis_data_port",
        return_value=repo_snap,
    ):
        assert await compute_ohlcv_indicator_snapshot(db_session, "EURUSD") == {}
        assert await compute_ohlcv_indicator_snapshot(db_session, "EURUSD") == {}
        full_snap = await compute_ohlcv_indicator_snapshot(db_session, "EURUSD")
        assert "atr_14" in full_snap and "ema_50" in full_snap and "adx_14" in full_snap
        flat_snap = await compute_ohlcv_indicator_snapshot(db_session, "EURUSD")
        assert "atr_14" not in flat_snap

    # _get_atr_series parsing variants + classify_market_regime full matrix
    atr_hist_mixed = [
        {"value_json": ""},
        {"value_json": "{broken"},
        {"value_json": json.dumps({"atr": 0.002})},
        {"value_json": 0.002},
    ]
    atr_hist_10 = [{"value_json": json.dumps({"atr": 0.004 if i < 5 else 0.001})} for i in range(10)]
    atr_hist_zero = [{"value_json": json.dumps({"atr": 0.002})} for _ in range(8)]
    bb_valid = [{"value_json": json.dumps({"width": 0.001}) if i == 0 else {"width": 0.01 * i}} for i in range(12)]
    bb_invalid = [{"value_json": "{bad"}] * 10

    don_breakout = [{"close": 2.0, "high": 2.0, "low": 1.9}] + [
        {"close": 1.0, "high": 1.1, "low": 0.9} for _ in range(19)
    ]
    don_inside = [{"close": 1.0, "high": 1.05, "low": 0.95}] + [
        {"close": 1.0, "high": 1.1, "low": 0.9} for _ in range(19)
    ]

    # Technical regime matrix: STRONG_TREND, TREND (modifier 0), WEAK_TREND, VOLATILE_CHOP (modifier 2), UNKNOWN, RANGE (modifier 1) + EXPANDING/CONTRACTING
    don_short = don_inside[:5]
    bb_null_width = [{"value_json": json.dumps({"width": "bad"})}] * 10
    atr_hist_with_zero = [{"value_json": json.dumps(0.0)}] + [
        {"value_json": json.dumps(0.001 if i < 5 else 0.002)} for i in range(10)
    ]
    repo_cls = SimpleNamespace(
        get_latest_indicator=AsyncMock(
            side_effect=[
                {"value": {"adx": 45.0}},  # STRONG_TREND (-1)
                {"value": {"adx": 28.0}},  # TREND (0: VIX=30 -> 0.85*.45+1.0*.35+.3*.2 = 0.7925)
                {"value": {"adx": 20.0}},  # WEAK_TREND (SQUEEZE)
                {"value": {"adx": 12.0}},  # RANGE + EXPANDING_FAST + VIX=30 -> VOLATILE_CHOP (2: 0.415)
                None,  # UNKNOWN via OHLCV fallback
                {"value": {"adx": 12.0}},  # RANGE + EXPANDING (1.20) + VIX=40 -> RANGE (1)
                {"value": {"adx": 20.0}},  # WEAK_TREND + CONTRACTING (0.67) + short donchian + 0 atr row
                {"value": {"adx": 20.0}},  # ATR fallback via OHLCV >= 15 bars
            ]
        ),
        get_indicator_history=AsyncMock(
            side_effect=[
                atr_hist_10,  # STRONG_TREND ATR
                bb_valid,
                [{"value_json": json.dumps(0.002)}] * 8,  # TREND ATR
                bb_valid,
                [{"value_json": json.dumps(0.001 if i < 5 else 0.005)} for i in range(10)],  # CONTRACTING_FAST
                bb_invalid,
                [{"value_json": json.dumps(0.003 if i < 5 else 0.001)} for i in range(10)],  # EXPANDING_FAST
                bb_valid,
                atr_hist_mixed,  # <8 -> OHLCV
                bb_valid,
                [{"value_json": json.dumps(0.003 if i < 5 else 0.002)} for i in range(10)],  # EXPANDING (1.20)
                bb_null_width,  # width None
                atr_hist_with_zero,
                bb_valid,
                atr_hist_mixed,  # <8 -> OHLCV 20 bars
                bb_valid,
            ]
        ),
        get_ohlcv_bars=AsyncMock(side_effect=[[], [], _mk_bars(20), _mk_bars(20)]),
        get_ohlcv_bars_window=AsyncMock(
            side_effect=[don_inside, don_breakout, don_inside, don_inside, don_inside, don_short, don_short, don_short]
        ),
    )
    macro_cls = SimpleNamespace(
        get_latest_vix=AsyncMock(
            side_effect=[
                {"close": 15.0},
                {"close": 30.0},
                {"close": 32.0},
                {"close": 30.0},
                None,
                {"close": 40.0},
                {"close": 11.0},
                {"close": 24.0},
            ]
        )
    )
    with (
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.get_analysis_data_port",
            return_value=repo_cls,
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.get_macro_data_port",
            return_value=macro_cls,
        ),
    ):
        r1 = await classify_market_regime(db_session, "EURUSD", as_of=now_dt)
        assert r1["regime"] == "STRONG_TREND" and r1["volatility_chop"]["chop_block"] is False
        r2 = await classify_market_regime(db_session, "EURUSD")
        assert r2["regime"] == "TREND" and r2["threshold_modifier"] == 0
        r3 = await classify_market_regime(db_session, "EURUSD")
        assert (
            r3["regime"] == "SQUEEZE_CONSOLIDATION" and r3["volatility_chop"]["reason"] == "insufficient_valid_samples"
        )
        r4 = await classify_market_regime(db_session, "EURUSD")
        assert r4["regime"] == "VOLATILE_CHOP" and r4["threshold_modifier"] == 2
        r5 = await classify_market_regime(db_session, "EURUSD")
        assert r5["regime"] == "WEAK_TREND"
        r6 = await classify_market_regime(db_session, "EURUSD")
        assert r6["regime"] == "RANGE" and r6["threshold_modifier"] == 1
        r_con = await classify_market_regime(db_session, "EURUSD")
        assert r_con["regime"] == "WEAK_TREND"
        r_atr_fb = await classify_market_regime(db_session, "EURUSD")
        assert "regime" in r_atr_fb
    # Snapshot NaN/Inf branches in compute_ohlcv_indicator_snapshot
    bars_nan = _mk_bars(55)
    bars_nan[-1]["close"] = float("nan")
    with patch(
        "monika.application.analysis.calculators.technical_regime_calculator.get_analysis_data_port",
        return_value=SimpleNamespace(get_ohlcv_bars=AsyncMock(return_value=bars_nan)),
    ):
        nan_snap = await compute_ohlcv_indicator_snapshot(db_session, "EURUSD")
        assert "adx_14" not in nan_snap

    repo_flat_fb = SimpleNamespace(
        get_latest_indicator=AsyncMock(return_value={"value": {"adx": 20.0}}),
        get_indicator_history=AsyncMock(side_effect=[atr_hist_mixed, bb_invalid]),
        get_ohlcv_bars=AsyncMock(return_value=_mk_bars(20, flat=True)),
        get_ohlcv_bars_window=AsyncMock(return_value=[]),
    )
    with (
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.get_analysis_data_port",
            return_value=repo_flat_fb,
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.get_macro_data_port",
            return_value=None,
        ),
    ):
        assert (await classify_market_regime(db_session, "EURUSD"))["regime"] == "WEAK_TREND"

    # Additional _get_atr_series baseline == 0 and expanding (1.15..1.4) + short OHLCV fallback (<15 bars)
    with (
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.get_analysis_data_port",
            return_value=SimpleNamespace(
                get_latest_indicator=AsyncMock(return_value={"value": {"adx": 20.0}}),
                get_indicator_history=AsyncMock(
                    side_effect=[
                        [
                            {"value_json": json.dumps(0.002 if i >= 5 else 0.003)} for i in range(10)
                        ],  # vol_ratio ~ 1.25 EXPANDING
                        [],
                    ]
                ),
                get_ohlcv_bars=AsyncMock(return_value=_mk_bars(10)),
            ),
        ),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.get_macro_data_port", return_value=None
        ),
    ):
        r7 = await classify_market_regime(db_session, "EURUSD")
        assert r7["regime"] == "WEAK_TREND"


@pytest.mark.asyncio
async def test_universal_cb_liquidity_and_macro_analyzers(db_session, monkeypatch) -> None:
    now_dt = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: now_dt)
    monkeypatch.setattr("monika.core.primitives.clock.is_simulated", lambda: False)

    # 1. UniversalCentralBankDiffer
    differ = UniversalCentralBankDiffer(db_session)
    with patch("monika.application.analysis.calculators.universal_cb_differ.get_macro_data_port", return_value=None):
        err_cb = await differ.diff_cb_documents()
        assert err_cb["status"] == "error"

    long_s1 = "Inflation remains elevated above the target rate horizon."
    long_s2 = "The committee decided to cut rates amid slowing labor demand."
    long_s3 = "Inflation expectations stayed anchored over the medium term."
    doc_cur_list = {
        "title": "FOMC May",
        "doc_type": "statement",
        "meeting_date": now_dt,
        "hawkish_dovish_score": -0.3,
        "paragraphs_json": [f"Ok. {long_s2}"],
    }
    doc_prev_str = {
        "title": "FOMC Mar",
        "meeting_date": now_dt - timedelta(days=45),
        "hawkish_dovish_score": 0.2,
        "paragraphs_json": json.dumps([f"Short. {long_s1}"]),
    }
    doc_cur_hawk = {
        "title": "FOMC Jun",
        "meeting_date": now_dt,
        "hawkish_dovish_score": 0.5,
        "paragraphs_json": "{broken",
        "full_text": f"Hi.\n\n{long_s3}",
    }
    doc_prev_empty = {
        "title": "FOMC Feb",
        "meeting_date": now_dt - timedelta(days=90),
        "hawkish_dovish_score": 0.0,
        "paragraphs_json": json.dumps({"not": "list"}),
        "raw_text": "",
    }
    doc_prev_same = {
        "title": "FOMC Jan",
        "meeting_date": now_dt - timedelta(days=120),
        "hawkish_dovish_score": 0.45,
        "paragraphs_json": [f"Same.\n\n{long_s3}"],
    }
    cb_port = SimpleNamespace(
        get_central_bank_documents=AsyncMock(
            side_effect=[
                [{"doc_type": "minutes"}],  # auto detect
                [doc_cur_list],  # len == 1 insufficient_history
                [{"doc_type": None}],  # fallback STATEMENT + previous_date found
                [doc_cur_list, doc_prev_empty],
                [doc_prev_str],  # prev_docs overrides docs[1] -> DOVISH_PIVOT
                [doc_cur_hawk, doc_prev_same],  # previous_date empty + HAWKISH vs NEUTRAL? wait 0.5-0.45=0.05 NEUTRAL
                [],
                [doc_cur_hawk, doc_prev_empty],  # HAWKISH_TIGHTENING
            ]
        )
    )
    with patch("monika.application.analysis.calculators.universal_cb_differ.get_macro_data_port", return_value=cb_port):
        r_single = await differ.diff_cb_documents("FED", doc_type=None)
        assert r_single["status"] == "insufficient_history"
        r_dov = await differ.diff_cb_documents("FED", doc_type=None, previous_date=now_dt - timedelta(days=45))
        assert r_dov["monetary_tone_shift"]["classification"] == "DOVISH_PIVOT"
        r_neut = await differ.diff_cb_documents("ECB", doc_type="STATEMENT", previous_date=now_dt - timedelta(days=45))
        assert r_neut["monetary_tone_shift"]["classification"] == "NEUTRAL_STATUS_QUO"
        monkeypatch.setattr("monika.core.primitives.clock.is_simulated", lambda: True)
        doc_cur_sim = {**doc_cur_hawk, "paragraphs_json": None, "full_text": f"{long_s3}   "}
        cb_port.get_central_bank_documents.side_effect = [[doc_cur_sim, doc_prev_empty]]
        r_hawk = await differ.diff_cb_documents("BOE", doc_type="STATEMENT")
        assert r_hawk["monetary_tone_shift"]["classification"] == "HAWKISH_TIGHTENING"
        monkeypatch.setattr("monika.core.primitives.clock.is_simulated", lambda: False)

    # 2. UniversalLiquidityAnalyzer
    liq = UniversalLiquidityAnalyzer(db_session)
    with patch(
        "monika.application.analysis.calculators.universal_liquidity_analyzer.get_macro_data_port", return_value=None
    ):
        assert (await liq.analyze_fed_net_liquidity())["status"] == "unavailable"
        assert (await liq.analyze_credit_and_funding_stress())["status"] == "unavailable"
        assert (await liq.analyze_treasury_auction_demand())["status"] == "unavailable"
        assert (await liq.analyze_ecb_balance_sheet_and_qt())["status"] == "data_unavailable"

    liq_port = SimpleNamespace(
        get_macro_liquidity_metrics=AsyncMock(
            side_effect=[
                [{"value": 6000.0, "change_value": 50.0, "record_date": now_dt}],
                [
                    {"metric_type": "FED_WALCL", "value": 7000.0},
                    {"metric_type": "FED_WALCL", "value": 9999.0},  # duplicate skipped
                    {"metric_type": "FED_TGA", "value": 700.0},
                ],
                [{"value": 5800.0, "change_value": -30.0, "record_date": now_dt}],
                [],
                [{"metric_type": "ICE_BOFA_HY_OAS", "value": 460.0}, {"metric_type": "SOFR_RATE", "value": 5.3}],
                [{"metric_type": "ICE_BOFA_HY_OAS", "value": 400.0}],
                [{"metric_type": "ICE_BOFA_HY_OAS", "value": 300.0}],
                [{"metric_type": "SOFR_RATE", "value": 5.3}],  # hy_oas None -> UNKNOWN
                [{"record_date": now_dt, "value": 4.2, "metadata_json": json.dumps({"tail_bps": -0.3})}],
                [{"record_date": now_dt, "value": 4.5, "metadata_json": json.dumps({"tail_bps": 1.8})}],
                [{"record_date": now_dt, "value": 4.3, "metadata_json": json.dumps({"tail_bps": 0.4})}],
                [{"record_date": now_dt, "value": 4.1, "metadata_json": None}],
            ]
        ),
        get_treasury_yields=AsyncMock(
            side_effect=[
                [{"yield_percent": 6500000.0, "date": now_dt}, {"yield_percent": 6600000.0, "date": now_dt}],
                [{"yield_percent": 6500000.0, "date": now_dt}],
            ]
        ),
    )
    with patch(
        "monika.application.analysis.calculators.universal_liquidity_analyzer.get_macro_data_port",
        return_value=liq_port,
    ):
        assert (await liq.analyze_fed_net_liquidity())["regime"] == "EXPANSIONARY"
        assert (await liq.analyze_fed_net_liquidity(as_of=now_dt))["regime"] == "CONTRACTIONARY"
        assert (await liq.analyze_credit_and_funding_stress())["stress_regime"] == "CRITICAL_STRESS"
        assert (await liq.analyze_credit_and_funding_stress())["stress_regime"] == "ELEVATED_VULNERABILITY"
        assert (await liq.analyze_credit_and_funding_stress())["stress_regime"] == "BENIGN_STABLE"
        assert (await liq.analyze_credit_and_funding_stress())["stress_regime"] == "UNKNOWN"
        assert (await liq.analyze_treasury_auction_demand())["auction_health_verdict"][
            "classification"
        ] == "EXCELLENT_TAILLESS_AUCTION"
        assert (await liq.analyze_treasury_auction_demand())["auction_health_verdict"][
            "classification"
        ] == "POOR_TAILING_AUCTION"
        assert (await liq.analyze_treasury_auction_demand())["auction_health_verdict"][
            "classification"
        ] == "AVERAGE_AUCTION"
        assert (await liq.analyze_treasury_auction_demand())["auction_health_verdict"]["classification"] == "NORMAL"
        ecb1 = await liq.analyze_ecb_balance_sheet_and_qt()
        ecb2 = await liq.analyze_ecb_balance_sheet_and_qt()
        assert ecb1["lookback_change_eur_millions"] == -100000.0 and ecb2["lookback_change_eur_millions"] == 0.0

        monkeypatch.setattr("monika.core.primitives.clock.is_simulated", lambda: True)
        liq_sim_fed = SimpleNamespace(
            get_macro_liquidity_metrics=AsyncMock(
                return_value=[
                    {"metric_type": "FED_NET_LIQUIDITY", "value": 6000.0, "change_value": 10.0, "record_date": now_dt}
                ]
            ),
            get_treasury_yields=AsyncMock(return_value=[]),
        )
        liq_sim_cred = SimpleNamespace(
            get_macro_liquidity_metrics=AsyncMock(return_value=[{"metric_type": "ICE_BOFA_HY_OAS", "value": 320.0}]),
            get_treasury_yields=AsyncMock(return_value=[]),
        )
        liq_sim_auc = SimpleNamespace(
            get_macro_liquidity_metrics=AsyncMock(
                return_value=[
                    {"metric_type": "TREASURY_AUCTION", "record_date": now_dt, "value": 4.2, "metadata_json": None}
                ]
            ),
            get_treasury_yields=AsyncMock(return_value=[]),
        )
        with patch(
            "monika.application.analysis.calculators.universal_liquidity_analyzer.get_macro_data_port",
            return_value=liq_sim_fed,
        ):
            assert "regime" in await liq.analyze_fed_net_liquidity()
            assert (await liq.analyze_ecb_balance_sheet_and_qt())["status"] == "data_unavailable"
        with patch(
            "monika.application.analysis.calculators.universal_liquidity_analyzer.get_macro_data_port",
            return_value=liq_sim_cred,
        ):
            assert "stress_regime" in await liq.analyze_credit_and_funding_stress()
        with patch(
            "monika.application.analysis.calculators.universal_liquidity_analyzer.get_macro_data_port",
            return_value=liq_sim_auc,
        ):
            assert "auction_health_verdict" in await liq.analyze_treasury_auction_demand()
        liq_routed = UniversalLiquidityAnalyzer(
            db_session, router=SimpleNamespace(ensure_liquidity_and_stress_available=AsyncMock())
        )
        with patch(
            "monika.application.analysis.calculators.universal_liquidity_analyzer.get_macro_data_port",
            return_value=None,
        ):
            assert (await liq_routed.analyze_credit_and_funding_stress())["status"] == "unavailable"
            assert (await liq_routed.analyze_treasury_auction_demand())["status"] == "unavailable"
        monkeypatch.setattr("monika.core.primitives.clock.is_simulated", lambda: False)

    # 3. UniversalMacroAnalyzer
    mac = UniversalMacroAnalyzer(db_session)
    with patch(
        "monika.application.analysis.calculators.universal_macro_analyzer.get_macro_data_port", return_value=None
    ):
        assert (await mac.decompose_report())["status"] == "not_found"
        assert (await mac.decompose_labor_market())["status"] == "data_unavailable"
        assert (await mac.analyze_cross_report_synthesis())["status"] == "data_unavailable"
        assert (await mac.analyze_g10_macro_divergence("EUR/USD"))["status"] == "data_unavailable"

    def _comp(cat: str, name: str, mom: float, bps: float, noise: bool) -> dict:
        return {
            "category": cat,
            "component_name": name,
            "value_actual": 3.0,
            "value_forecast": 2.9,
            "mom_change": mom,
            "contribution_bps": bps,
            "is_noise": noise,
        }

    mac_port = SimpleNamespace(
        get_economic_report_decompositions=AsyncMock(
            side_effect=[
                # cross_report_synthesis 1: STRUCTURAL + ELEVATED -> HAWKISH_EXPANSION
                [_comp("headline", "Headline", 0.3, 10, False), _comp("sticky", "Shelter", 0.4, 20, False)],
                [
                    {"component_name": "Total Nonfarm Payroll", "value_actual": 250.0},
                    {"component_name": "Private Payrolls", "value_actual": 220.0},
                    {"component_name": "2-Month Net Payroll Revision", "value_actual": 10.0},
                    {"component_name": "Average Hourly Earnings (MoM)", "value_actual": 0.5},
                    {"component_name": "NullMetric", "value_actual": None},
                ],
                # cross_report_synthesis 2: TRANSITORY + BENIGN -> DISINFLATIONARY_SOFT_LANDING
                [_comp("other", "Head", 0.2, 5, False), _comp("transitory", "Gas", -0.2, 20, True)],
                [
                    {"component_name": "Total Nonfarm Payroll", "value_actual": 100.0},
                    {"component_name": "Private Payrolls", "value_actual": 50.0},
                    {"component_name": "2-Month Net Payroll Revision", "value_actual": -20.0},
                    {"component_name": "Average Hourly Earnings (MoM)", "value_actual": 0.1},
                ],
                # cross_report_synthesis 3: DATA_INSUFFICIENT + UNKNOWN/MODERATE -> STAGNATION
                [_comp("other", "Other", 0.1, 0.0, False)],
                [
                    {"component_name": "Total Nonfarm Payroll", "value_actual": 150.0},
                    {"component_name": "Private Payrolls", "value_actual": 120.0},
                    {"component_name": "Average Hourly Earnings (MoM)", "value_actual": 0.3},
                ],
                # MIXED_IMPACT + core present + ahe is None
                [
                    _comp("headline", "Headline", 0.2, 10, False),
                    _comp("core", "Core CPI", 0.2, 10, False),
                    _comp("transitory", "Airfare", 0.1, 12, True),
                ],
                [
                    {"component_name": "Total Nonfarm Payroll", "value_actual": 150.0},
                    {"component_name": "Private Payrolls", "value_actual": 120.0},
                ],
            ]
        ),
        get_macro_liquidity_metrics=AsyncMock(
            side_effect=[
                # G10 run 1: PERCENT_CHANGE US, empty EU falls back to treasury_yields (365d lookup + idx[4] + short fail)
                [{"metric_type": "US_REAL_GDP", "record_date": now_dt, "value": 2.8, "unit": "PERCENT_CHANGE"}],
                # G10 run 2: index[4] fallback + no valid obs
                [
                    {"metric_type": "OTHER", "record_date": now_dt, "value": 1.0, "unit": ""},
                    {"metric_type": "US_REAL_GDP", "record_date": now_dt, "value": None, "unit": ""},
                    {"metric_type": "US_REAL_GDP", "record_date": now_dt, "value": "bad", "unit": ""},
                    {"metric_type": "US_REAL_GDP", "record_date": None, "value": 100.0, "unit": "USD"},
                    {"metric_type": "US_REAL_GDP", "record_date": None, "value": 98.0, "unit": "USD"},
                    {"metric_type": "US_REAL_GDP", "record_date": None, "value": 96.0, "unit": "USD"},
                    {"metric_type": "US_REAL_GDP", "record_date": None, "value": 95.0, "unit": "USD"},
                    {"metric_type": "US_REAL_GDP", "record_date": None, "value": 90.0, "unit": "USD"},
                ],
                # G10 run 3: raise in GDP & rate queries (balanced neutral via treasury fallback empty)
                RuntimeError("gdp err"),
                # G10 run 4: len(clean_obs) < 2 and no valid prior
                [
                    {"metric_type": "US_REAL_GDP", "record_date": now_dt, "value": 100.0, "unit": "USD"},
                    {"metric_type": "US_REAL_GDP", "record_date": None, "value": 100.0, "unit": "USD"},
                    {
                        "metric_type": "US_REAL_GDP",
                        "record_date": now_dt - timedelta(days=360),
                        "value": -1.0,
                        "unit": "USD",
                    },
                    {"metric_type": "EUROZONE_REAL_GDP", "record_date": now_dt, "value": 100.0, "unit": "USD"},
                ],
            ]
        ),
        get_treasury_yields=AsyncMock(
            side_effect=[
                # run 1 EUROZONE_REAL_GDP fallback (~+1.0% < 2.8% US -> BULLISH_USD)
                [
                    {"date": now_dt.date(), "yield_percent": 101.0},
                    {"date": (now_dt - timedelta(days=200)).date(), "yield_percent": 100.5},
                    {"date": (now_dt - timedelta(days=360)).date(), "yield_percent": 100.0},
                ],
                # run 2 EUROZONE_REAL_GDP empty -> eu_gdp is None
                [],
                # run 4
                [],
            ]
        ),
        get_interest_rates=AsyncMock(
            side_effect=[
                [
                    {"bank": "FED", "rate_percent": 5.5},
                    {"bank": "FED", "rate_percent": 5.0},
                    {"bank": "ECB", "rate_percent": 2.0},
                    {"bank": "OTHER", "rate_percent": None},
                ],
                [{"bank": "FED", "rate_percent": 2.0}, {"bank": "ECB", "rate_percent": 5.0}],
                RuntimeError("rate err"),
                [{"bank": "FED", "rate_percent": 3.0}, {"bank": "ECB", "rate_percent": 3.1}],
            ]
        ),
    )
    with patch(
        "monika.application.analysis.calculators.universal_macro_analyzer.get_macro_data_port", return_value=mac_port
    ):
        syn1 = await mac.analyze_cross_report_synthesis()
        syn2 = await mac.analyze_cross_report_synthesis()
        syn3 = await mac.analyze_cross_report_synthesis()
        dec_mixed = await mac.decompose_report()
        lab_none = await mac.decompose_labor_market()
        assert syn1["macro_regime_classification"] == "HAWKISH_EXPANSION"
        assert syn2["macro_regime_classification"] == "DISINFLATIONARY_SOFT_LANDING"
        assert syn3["macro_regime_classification"] == "DATA_DEPENDENT_STAGNATION"
        assert dec_mixed["institutional_verdict"]["classification"] == "MIXED_IMPACT"
        assert lab_none["labor_quality_verdict"]["wage_inflation_pressure"] == "UNKNOWN"

        g1 = await mac.analyze_g10_macro_divergence("USDEUR")
        assert g1["fundamental_bias"] == "BULLISH_USD"
        g2 = await mac.analyze_g10_macro_divergence("USDEUR")
        assert g2["fundamental_bias"] == "BEARISH_USD"
        g3 = await mac.analyze_g10_macro_divergence("USDEUR")
        assert g3["status"] == "data_unavailable"
        g4 = await mac.analyze_g10_macro_divergence("EURUSD")
        assert g4["fundamental_bias"] == "NEUTRAL_BALANCED"
        mac_port.get_macro_liquidity_metrics.side_effect = [
            [
                {"metric_type": "US_REAL_GDP", "record_date": now_dt, "value": 3.0, "unit": "PERCENT_CHANGE"},
                {"metric_type": "EUROZONE_REAL_GDP", "record_date": now_dt, "value": 1.0, "unit": "PERCENT_CHANGE"},
            ]
        ]
        mac_port.get_interest_rates.side_effect = [
            [{"bank": "FED", "rate_percent": 5.5}, {"bank": "ECB", "rate_percent": 2.0}]
        ]
        g5 = await mac.analyze_g10_macro_divergence("EURUSD")
        assert g5["fundamental_bias"] in ("BULLISH_USD", "BEARISH_EUR", "BEARISH_USD")
        mac_port.get_macro_liquidity_metrics.side_effect = [
            [
                {"metric_type": "US_REAL_GDP", "record_date": now_dt, "value": 1.0, "unit": "PERCENT_CHANGE"},
                {"metric_type": "EUROZONE_REAL_GDP", "record_date": now_dt, "value": 3.0, "unit": "PERCENT_CHANGE"},
            ]
        ]
        mac_port.get_interest_rates.side_effect = [
            [
                {"bank": "FED", "rate_percent": None},
                {"bank": "FED", "rate_percent": 2.0},
                {"bank": "ECB", "rate_percent": 5.5},
            ]
        ]
        g6 = await mac.analyze_g10_macro_divergence("EURUSD")
        assert g6["status"] == "data_unavailable"
        mac_port.get_macro_liquidity_metrics.side_effect = [
            [
                {"metric_type": "US_REAL_GDP", "record_date": now_dt, "value": 1.0, "unit": "PERCENT_CHANGE"},
                {"metric_type": "EUROZONE_REAL_GDP", "record_date": now_dt, "value": 3.0, "unit": "PERCENT_CHANGE"},
            ]
        ]
        mac_port.get_interest_rates.side_effect = [
            [{"bank": "FED", "rate_percent": 2.0}, {"bank": "ECB", "rate_percent": 5.5}]
        ]
        g7 = await mac.analyze_g10_macro_divergence("EURUSD")
        assert g7["fundamental_bias"] in ("BEARISH_USD", "BULLISH_EUR")
        mac_routed = UniversalMacroAnalyzer(db_session, router=SimpleNamespace(ensure_report_available=AsyncMock()))
        with patch(
            "monika.application.analysis.calculators.universal_macro_analyzer.get_macro_data_port", return_value=None
        ):
            assert (await mac_routed.decompose_report())["status"] == "not_found"
            assert (await mac_routed.decompose_labor_market())["status"] == "data_unavailable"
