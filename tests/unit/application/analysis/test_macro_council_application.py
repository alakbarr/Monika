"""Comprehensive Fase 4 tests for Macro-Regime Archetype Council application layer."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.calculators.macro_regime_grounding import (
    build_grounding_packet,
    classify_council_asset_class,
    compute_macro_regime_pillars,
    detect_council_archetype,
    is_us3_quiet_window_et,
)
from monika.application.analysis.council.macro_council_dispatch import dispatch_macro_council_cycle
from monika.application.analysis.council.macro_council_runner import MacroCouncilRunner
from monika.application.analysis.prompt.macro_council_schemas import (
    validate_zero_hallucination_payload,
)
from monika.application.analysis.tools.mixins.submission_bracket_validator import SubmissionBracketValidator
from monika.application.analysis.validators.output_verifier import OutputVerifier
from monika.application.analysis.validators.precommit_gate import TradePreCommitGate
from monika.application.analytics.paper_fill_evaluator import PaperFillEvaluator
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.pit_ai_runner import _run_macro_council_pit_step
from monika.application.execution.service.position_synchronizer import PositionSynchronizerComponent
from monika.application.scheduler.position_exit_reviewer import PositionExitReviewer
from monika.application.scheduler.trailing_stop_manager import TrailingStopManager
from monika.application.validation.data_validator import is_spread_acceptable
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.core.risk.quant_scorecard import (
    MACRO_COUNCIL_SCORECARD_KEY,
    MACRO_COUNCIL_SLOT,
    build_macro_council_scorecard,
)
from monika.core.risk.trailing_math import FIXED_HORIZON_MODE, build_macro_council_exit_override
from monika.domain.ports.analytics_store_port import BarSnapshot


def _council_settings() -> dict[str, Any]:
    patch = StrategyProfileService.build_settings_patch("penta_multi_asset")
    return {"trading": patch["trading"]}


def _make_bars(
    closes: list[float],
    *,
    start: datetime = datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    step_hours: int = 1,
    spread_hl: float = 10.0,
) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    for i, c in enumerate(closes):
        bars.append(
            {
                "timestamp": start + timedelta(hours=i * step_hours),
                "open": c - spread_hl * 0.1,
                "high": c + spread_hl,
                "low": c - spread_hl,
                "close": c,
                "volume": 1000.0,
            }
        )
    return bars


def _make_uptrend_pullback_bars() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    # D1 clear uptrend above SMA20
    d1_closes = [18000.0 + i * 60.0 for i in range(40)]
    # H4 strong uptrend then sharp pullback so RSI(14) <= 48 while ADX(14) >= 16
    h4_closes = [19000.0 + i * 28.0 for i in range(60)] + [20600.0 - i * 45.0 for i in range(10)]
    # H1 steady bars ending near last H4 close
    h1_closes = [20200.0 + (i % 5) * 2.0 for i in range(60)]
    return (
        _make_bars(h1_closes, step_hours=1, spread_hl=15.0),
        _make_bars(h4_closes, step_hours=4, spread_hl=40.0),
        _make_bars(d1_closes, step_hours=24, spread_hl=100.0),
    )


def _make_fake_macro_port(*, risk_off: bool = False, news_4h: bool = False) -> Any:
    if risk_off:
        metrics = {
            "FED_NET_LIQUIDITY": [{"value": 5800.0}, {"value": 5900.0}],
            "HY_OAS": [{"value": 4.8}, {"value": 4.1}],
            "YAHOO_VIX3M": [{"value": 24.0}],
            "YAHOO_SPY": [{"value": 490.0}, {"value": 520.0}],
        }
        vix = [{"close": 31.0}]
        dxy = [{"close": 107.0}, {"close": 104.5}]
        fg = [{"value": 86.0}]
        cot = [{"asset_mgr_long": 50, "asset_mgr_short": 200}]
    else:
        metrics = {
            "FED_NET_LIQUIDITY": [{"value": 6100.0}, {"value": 6020.0}],
            "HY_OAS": [{"value": 3.1}, {"value": 3.4}],
            "YAHOO_VIX3M": [{"value": 20.5}],
            "YAHOO_SPY": [{"value": 530.0}, {"value": 518.0}],
        }
        vix = [{"close": 15.0}]
        dxy = [{"close": 102.0}, {"value": 104.0, "close": 104.0}]
        fg = [{"value": 24.0}]
        cot = [{"asset_mgr_long": 300, "asset_mgr_short": 100}]

    port = MagicMock()
    port.get_macro_metrics_by_type = AsyncMock(return_value=metrics)
    port.get_vix_series = AsyncMock(return_value=vix)
    port.get_latest_dxy = AsyncMock(return_value=dxy)
    port.get_fear_greed_series = AsyncMock(return_value=fg)
    port.get_cot_reports = AsyncMock(return_value=cot)
    port.has_upcoming_high_impact_event = AsyncMock(return_value=news_4h)
    return port


def _make_fake_analysis_port(
    h1: list[dict[str, Any]],
    h4: list[dict[str, Any]],
    d1: list[dict[str, Any]],
) -> Any:
    async def _get_ohlcv(_sym: str, tf: str, **_kwargs: Any) -> list[dict[str, Any]]:
        if tf == "H1":
            return h1
        if tf == "H4":
            return h4
        return d1

    port = MagicMock()
    port.get_ohlcv_bars = AsyncMock(side_effect=_get_ohlcv)
    return port


def test_grounding_helpers_asset_classes_quiet_window_pillars_and_all_archetypes() -> None:
    assert classify_council_asset_class("USTEC") == "Indices"
    assert classify_council_asset_class("DE30") == "Indices"
    assert classify_council_asset_class("XAUEUR") == "Metals"
    assert classify_council_asset_class("XTIUSD") == "Energy"
    assert classify_council_asset_class("BTCUSD") == "Crypto"
    assert classify_council_asset_class("GBPJPY") == "FX_Crosses"
    assert classify_council_asset_class("AAPL") is None

    # 13:15 UTC in summer EDT == 09:15 ET (inside [08:55, 09:45] ET quiet window)
    assert is_us3_quiet_window_et(datetime(2026, 7, 1, 13, 15, tzinfo=UTC)) is True
    assert is_us3_quiet_window_et(datetime(2026, 7, 1, 13, 15)) is True  # naive UTC normalized
    assert is_us3_quiet_window_et(datetime(2026, 7, 1, 16, 0, tzinfo=UTC)) is False

    # Pillars: RISK_ON vs RISK_OFF vs Crypto F&G vs empty/NaN
    p_on = compute_macro_regime_pillars(
        {
            "metrics": {
                "FED_NET_LIQUIDITY": [{"value": 6100.0}, {"value": 6050.0}],
                "HY_OAS": [{"value": 3.0}, {"value": 3.2}],
                "YAHOO_VIX3M": [{"value": 20.0}],
                "YAHOO_SPY": [{"value": 520.0}, {"value": 510.0}],
            },
            "vix": [{"close": 14.0}],
            "dxy": [{"close": 101.0}, {"close": 103.0}],
            "cot": [{"asset_mgr_long": 200, "asset_mgr_short": 80}],
        },
        asset_class="Indices",
    )
    assert p_on["macro_regime"] == "RISK_ON"
    assert "TW_LIQUIDITY_EXPANDING" in p_on["allowed_tw_tags"]
    assert "TW_COT_NET_LONG" in p_on["allowed_tw_tags"]

    p_off = compute_macro_regime_pillars(
        {
            "metrics": {
                "FED_NET_LIQUIDITY": [{"value": 5800.0}, {"value": 5900.0}],
                "HY_OAS": [{"value": 4.9}, {"value": 4.0}],
                "YAHOO_VIX3M": [{"value": 24.0}],
                "YAHOO_SPY": [{"value": 490.0}, {"value": 520.0}],
            },
            "vix": [{"close": 30.0}],
            "dxy": [{"close": 107.0}, {"close": 104.0}],
            "cot": [{"asset_mgr_long": 50, "asset_mgr_short": 200}],
        },
        asset_class="Metals",
    )
    assert p_off["macro_regime"] == "RISK_OFF"
    assert "RK_COT_CROWDED_SHORT" in p_off["allowed_rk_tags"]

    p_crypto_fear = compute_macro_regime_pillars({"fear_greed": [{"value": 20.0}]}, asset_class="Crypto")
    assert "TW_CRYPTO_FEAR_EXTREME" in p_crypto_fear["allowed_tw_tags"]
    p_crypto_euph = compute_macro_regime_pillars({"fear_greed": [{"value": 85.0}]}, asset_class="Crypto")
    assert "RK_CRYPTO_EUPHORIA" in p_crypto_euph["allowed_rk_tags"]
    p_mid = compute_macro_regime_pillars(
        {
            "metrics": {"YAHOO_VIX3M": [{"value": 26.0}]},
            "vix": [{"close": 23.0}],
            "fear_greed": [{"value": 50.0}],
        },
        asset_class="Crypto",
    )
    assert p_mid["macro_regime"] == "NEUTRAL"
    p_cot_bal = compute_macro_regime_pillars(
        {"cot": [{"asset_mgr_long": 100, "asset_mgr_short": 110}]},
        asset_class="Indices",
    )
    assert p_cot_bal["allowed_tw_tags"] == [] and p_cot_bal["allowed_rk_tags"] == []
    p_nan = compute_macro_regime_pillars(
        {
            "metrics": {
                "FED_NET_LIQUIDITY": [{"value": None}, {"value": 1.0}],
                "HY_OAS": [{"value": float("nan")}, {"value": 1.0}],
            }
        },
        asset_class="FX_Crosses",
    )
    assert p_nan["macro_regime"] == "NEUTRAL"
    import pandas as pd
    from monika.application.analysis.calculators.macro_regime_grounding import _last_finite

    assert _last_finite(pd.Series(dtype=float)) is None

    # Archetype failure / edge cases
    now = datetime(2026, 4, 15, 14, 0, tzinfo=UTC)
    assert (
        detect_council_archetype("AAPL", "Unknown", h1_bars=[], h4_bars=[], d1_bars=[], decision_time_utc=now) is None
    )
    assert (
        detect_council_archetype("DE30", "Indices", h1_bars=[], h4_bars=[], d1_bars=[], decision_time_utc=now) is None
    )
    assert (
        detect_council_archetype(
            "DE30",
            "Indices",
            h1_bars=[{"open": 1}],
            h4_bars=[{"open": 1}],
            d1_bars=[{"open": 1}],
            decision_time_utc=now,
        )
        is None
    )
    bad_zero = _make_bars([0.0] * 40)
    assert (
        detect_council_archetype(
            "DE30", "Indices", h1_bars=bad_zero, h4_bars=bad_zero, d1_bars=bad_zero, decision_time_utc=now
        )
        is None
    )
    short_bars = _make_bars([100.0] * 10)
    assert (
        detect_council_archetype(
            "DE30", "Indices", h1_bars=short_bars, h4_bars=short_bars, d1_bars=short_bars, decision_time_utc=now
        )
        is None
    )
    flat_bars = _make_bars([100.0] * 60, spread_hl=0.0)
    assert (
        detect_council_archetype(
            "DE30", "Indices", h1_bars=flat_bars, h4_bars=flat_bars, d1_bars=flat_bars, decision_time_utc=now
        )
        is None
    )

    # A1_TREND_PB_BUY
    h1, h4, d1 = _make_uptrend_pullback_bars()
    a1 = detect_council_archetype("DE30", "Indices", h1_bars=h1, h4_bars=h4, d1_bars=d1, decision_time_utc=now)
    assert a1 is not None and a1["archetype_id"] == "A1_TREND_PB_BUY" and a1["direction"] == "BUY"

    # A2_RSI2_EXT_BUY (Crypto)
    c_d1 = _make_bars([65000.0] * 35, step_hours=24, spread_hl=500.0)
    c_h4 = _make_bars([65000.0] * 55 + [64800.0, 64500.0, 64200.0, 63900.0, 63600.0], step_hours=4, spread_hl=200.0)
    c_h1 = _make_bars([63600.0] * 40, step_hours=1, spread_hl=150.0)
    a2 = detect_council_archetype("BTCUSD", "Crypto", h1_bars=c_h1, h4_bars=c_h4, d1_bars=c_d1, decision_time_utc=now)
    assert a2 is not None and a2["archetype_id"] == "A2_RSI2_EXT_BUY" and a2["max_hold_hours"] == 72

    # A3_ASIA_SWEEP_BUY (Indices, D1 downtrend so A1 skipped)
    d1_dn = _make_bars([20000.0 - i * 40.0 for i in range(35)], step_hours=24, spread_hl=80.0)
    h4_dn = _make_bars([18600.0 - i * 5.0 for i in range(60)], step_hours=4, spread_hl=30.0)
    h1_sw = _make_bars([18300.0] * 40, step_hours=1, spread_hl=10.0)
    h1_sw[-1]["low"] = 18250.0
    h1_sw[-1]["close"] = 18310.0
    a3 = detect_council_archetype("DE30", "Indices", h1_bars=h1_sw, h4_bars=h4_dn, d1_bars=d1_dn, decision_time_utc=now)
    assert a3 is not None and a3["archetype_id"] == "A3_ASIA_SWEEP_BUY"

    # A4_24H_SWEEP_BUY and A4_24H_SWEEP_SELL (FX_Crosses)
    fx_d1 = _make_bars([190.0] * 35, step_hours=24, spread_hl=0.8)
    fx_h4 = _make_bars([190.0] * 60, step_hours=4, spread_hl=0.5)
    fx_h1_buy = _make_bars([190.0] * 40, step_hours=1, spread_hl=0.2)
    fx_h1_buy[-1]["low"] = 189.0
    fx_h1_buy[-1]["close"] = 190.1
    a4_b = detect_council_archetype(
        "GBPJPY", "FX_Crosses", h1_bars=fx_h1_buy, h4_bars=fx_h4, d1_bars=fx_d1, decision_time_utc=now
    )
    assert a4_b is not None and a4_b["archetype_id"] == "A4_24H_SWEEP_BUY" and a4_b["direction"] == "BUY"

    fx_h1_sell = _make_bars([190.0] * 40, step_hours=1, spread_hl=0.2)
    fx_h1_sell[-1]["high"] = 191.0
    fx_h1_sell[-1]["close"] = 189.9
    a4_s = detect_council_archetype(
        "GBPJPY", "FX_Crosses", h1_bars=fx_h1_sell, h4_bars=fx_h4, d1_bars=fx_d1, decision_time_utc=now
    )
    assert a4_s is not None and a4_s["archetype_id"] == "A4_24H_SWEEP_SELL" and a4_s["direction"] == "SELL"

    # A5_SESS_DRIFT_BUY (Energy)
    en_d1 = _make_bars([80.0 - i * 0.2 for i in range(35)], step_hours=24, spread_hl=1.0)
    en_h4 = _make_bars([72.0] * 55 + [72.5, 72.8, 73.0, 73.2, 73.5], step_hours=4, spread_hl=0.5)
    en_h1 = _make_bars([72.0] * 32 + [72.5, 72.8, 73.1, 73.4, 73.8, 74.0, 74.3, 74.8], step_hours=1, spread_hl=0.2)
    a5 = detect_council_archetype(
        "XTIUSD", "Energy", h1_bars=en_h1, h4_bars=en_h4, d1_bars=en_d1, decision_time_utc=now
    )
    assert a5 is not None and a5["archetype_id"] == "A5_SESS_DRIFT_BUY"

    # A6_MOM_CONT_BUY (Metals, hour=2 so A5 skipped, RSI14 in [52, 74], ADX >= 22)
    m_d1 = _make_bars([2400.0 - i * 3.0 for i in range(35)], step_hours=24, spread_hl=15.0)
    m_h4 = _make_bars(
        [2200.0 + (i % 2) * 3.0 for i in range(25)]
        + [2205.0 + i * 5.0 for i in range(28)]
        + [2335.0, 2325.0, 2318.0, 2312.0, 2316.0, 2320.0, 2324.0],
        step_hours=4,
        spread_hl=8.0,
    )
    m_h1 = _make_bars([2328.0] * 40, step_hours=1, spread_hl=5.0)
    a6 = detect_council_archetype(
        "XAUUSD",
        "Metals",
        h1_bars=m_h1,
        h4_bars=m_h4,
        d1_bars=m_d1,
        decision_time_utc=datetime(2026, 4, 15, 2, 0, tzinfo=UTC),
    )
    assert a6 is not None and a6["archetype_id"] == "A6_MOM_CONT_BUY"

    # No match returns None; NaN warmup (30 H4 bars -> EMA50 is NaN) & negative stop_loss fail closed
    no_h1 = _make_bars([190.0] * 40, step_hours=1, spread_hl=0.2)
    assert (
        detect_council_archetype(
            "GBPJPY", "FX_Crosses", h1_bars=no_h1, h4_bars=fx_h4, d1_bars=fx_d1, decision_time_utc=now
        )
        is None
    )
    short_h4 = _make_bars([190.0] * 30, step_hours=4, spread_hl=0.5)
    assert (
        detect_council_archetype(
            "GBPJPY", "FX_Crosses", h1_bars=no_h1, h4_bars=short_h4, d1_bars=fx_d1, decision_time_utc=now
        )
        is None
    )
    tiny_d1 = _make_bars([1.0 + i * 0.01 for i in range(35)], step_hours=24, spread_hl=0.2)
    tiny_h4 = _make_bars([2.0] * 60, step_hours=4, spread_hl=5.0)
    tiny_h1 = _make_bars([2.0] * 40, step_hours=1, spread_hl=0.1)
    tiny_h1[-1]["low"] = 0.5
    tiny_h1[-1]["close"] = 2.1
    assert (
        detect_council_archetype(
            "GBPJPY", "FX_Crosses", h1_bars=tiny_h1, h4_bars=tiny_h4, d1_bars=tiny_d1, decision_time_utc=now
        )
        is None
    )


@pytest.mark.asyncio
async def test_build_grounding_packet_full_and_fail_closed_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _council_settings()
    h1, h4, d1 = _make_uptrend_pullback_bars()
    a_port = _make_fake_analysis_port(h1, h4, d1)
    m_port = _make_fake_macro_port(risk_off=False, news_4h=False)
    mem_port = MagicMock()
    mem_port.list_settled_council_precedents = AsyncMock(
        return_value=[{"was_profitable": True}, {"was_profitable": False}]
    )
    now = datetime(2026, 4, 15, 16, 0, tzinfo=UTC)

    # Unknown symbol, US3 quiet window, no-setup bars, and missing p_cal fail closed
    assert (
        await build_grounding_packet(
            symbol="AAPL", decision_time_utc=now, analysis_data=a_port, macro_data=m_port, settings=settings
        )
        is None
    )
    assert (
        await build_grounding_packet(
            symbol="US500",
            decision_time_utc=datetime(2026, 7, 1, 13, 15, tzinfo=UTC),
            analysis_data=a_port,
            macro_data=m_port,
            settings=settings,
        )
        is None
    )
    empty_a = _make_fake_analysis_port([], [], [])
    assert (
        await build_grounding_packet(
            symbol="DE30", decision_time_utc=now, analysis_data=empty_a, macro_data=m_port, settings=settings
        )
        is None
    )
    from monika.application.analysis.calculators import macro_regime_grounding as mrg_mod

    with monkeypatch.context() as mp:
        mp.setattr(mrg_mod, "lookup_server_win_prob", lambda *_a: None)
        assert (
            await build_grounding_packet(
                symbol="DE30", decision_time_utc=now, analysis_data=a_port, macro_data=m_port, settings=settings
            )
            is None
        )

    # Huge spread fails closed (>6% of TP)
    assert (
        await build_grounding_packet(
            symbol="DE30",
            decision_time_utc=now,
            analysis_data=a_port,
            macro_data=m_port,
            settings=settings,
            spread_cost=999.0,
        )
        is None
    )

    # Happy path with default friction fallback & causal precedents
    pkt = await build_grounding_packet(
        symbol="DE30",
        decision_time_utc=now,
        analysis_data=a_port,
        macro_data=m_port,
        settings=settings,
        memory_store=mem_port,
    )
    assert pkt is not None
    assert pkt["symbol"] == "DE30"
    assert pkt["asset_class"] == "Indices"
    assert pkt["ev_positive"] is True
    assert pkt["hard_veto"] is False
    assert pkt["precedents_count"] == 2
    assert pkt["precedents_win_rate"] == 0.5
    m_port.get_cot_reports.assert_awaited_once()
    assert m_port.get_cot_reports.await_args.kwargs["publication_lag_days"] == 3

    # Hard veto when RISK_OFF + news_4h
    m_port_veto = _make_fake_macro_port(risk_off=True, news_4h=True)
    pkt_veto = await build_grounding_packet(
        symbol="DE30",
        decision_time_utc=now,
        analysis_data=a_port,
        macro_data=m_port_veto,
        settings=settings,
    )
    assert pkt_veto is not None and pkt_veto["hard_veto"] is True


def test_zero_hallucination_validator_all_branches() -> None:
    grounding = {
        "symbol": "DE30",
        "archetype_id": "A1_TREND_PB_BUY",
        "direction": "BUY",
        "allowed_tw_tags": ["TW_LIQUIDITY_EXPANDING", "TW_VOL_CONTANGO"],
        "allowed_rk_tags": ["RK_USD_SURGE"],
        "macro_tailwind_score": 2,
        "macro_risk_score": 1,
    }
    valid = {
        "symbol": "DE30",
        "archetype_id": "A1_TREND_PB_BUY",
        "direction": "BUY",
        "cited_tw_tags": ["TW_LIQUIDITY_EXPANDING"],
        "cited_rk_tags": ["RK_USD_SURGE"],
        "macro_tailwind_score": 2,
        "macro_risk_score": 1,
    }
    assert validate_zero_hallucination_payload(grounding, valid, check_scores=True) == (True, 0, 0, "ok")
    assert validate_zero_hallucination_payload(grounding, None)[0] is False
    assert validate_zero_hallucination_payload(grounding, {"cited_tw_tags": "bad"})[0] is False
    assert validate_zero_hallucination_payload(grounding, {**valid, "cited_tw_tags": ["TW_FAKE"]})[1] == 1
    assert validate_zero_hallucination_payload(grounding, {**valid, "cited_rk_tags": ["RK_FAKE"]})[1] == 1
    assert validate_zero_hallucination_payload(grounding, {**valid, "symbol": "US500"})[1] == 1
    assert validate_zero_hallucination_payload(grounding, {**valid, "archetype_id": "A6_MOM_CONT_BUY"})[1] == 1
    assert validate_zero_hallucination_payload(grounding, {**valid, "direction": "SELL"})[1] == 1
    assert (
        validate_zero_hallucination_payload(grounding, {**valid, "macro_tailwind_score": True}, check_scores=True)[0]
        is False
    )
    assert (
        validate_zero_hallucination_payload(grounding, {**valid, "macro_tailwind_score": 5}, check_scores=True)[2] == 3
    )


@pytest.mark.asyncio
async def test_macro_council_runner_happy_path_cache_and_all_fail_closed_roles() -> None:
    settings = _council_settings()
    h1, h4, d1 = _make_uptrend_pullback_bars()
    a_port = _make_fake_analysis_port(h1, h4, d1)
    m_port = _make_fake_macro_port(risk_off=False, news_4h=False)
    now = datetime(2026, 4, 15, 16, 0, tzinfo=UTC)

    pkt = await build_grounding_packet(
        symbol="DE30",
        decision_time_utc=now,
        analysis_data=a_port,
        macro_data=m_port,
        settings=settings,
    )
    assert pkt is not None

    def _ok_payloads() -> dict[str, dict[str, Any]]:
        return {
            "stage1_fundamental": {
                "macro_regime": pkt["macro_regime"],
                "cited_tw_tags": pkt["allowed_tw_tags"],
                "cited_rk_tags": pkt["allowed_rk_tags"],
                "macro_tailwind_score": pkt["macro_tailwind_score"],
                "macro_risk_score": pkt["macro_risk_score"],
                "summary": "Risk-on regime.",
            },
            "specialist_technical": {
                "symbol": "DE30",
                "archetype_id": pkt["archetype_id"],
                "direction": "BUY",
                "stance": "SUPPORT",
                "cited_tw_tags": pkt["allowed_tw_tags"][:1],
                "cited_rk_tags": [],
                "rationale": "Clean pullback.",
            },
            "specialist_sentiment": {
                "symbol": "DE30",
                "archetype_id": pkt["archetype_id"],
                "direction": "BUY",
                "stance": "SUPPORT",
                "cited_tw_tags": pkt["allowed_tw_tags"][:1],
                "cited_rk_tags": [],
                "rationale": "Constructive COT.",
            },
            "specialist_macro": {
                "symbol": "DE30",
                "archetype_id": pkt["archetype_id"],
                "direction": "BUY",
                "stance": "SUPPORT",
                "cited_tw_tags": pkt["allowed_tw_tags"][:1],
                "cited_rk_tags": [],
                "rationale": "Liquidity positive.",
            },
            "stage2_per_asset_primary": {
                "symbol": "DE30",
                "archetype_id": pkt["archetype_id"],
                "direction": "BUY",
                "proceed_to_debate": True,
                "cited_tw_tags": pkt["allowed_tw_tags"],
                "cited_rk_tags": [],
                "macro_tailwind_score": pkt["macro_tailwind_score"],
                "macro_risk_score": pkt["macro_risk_score"],
                "synthesis": "Proceed.",
            },
            "debate_bull": {
                "symbol": "DE30",
                "archetype_id": pkt["archetype_id"],
                "direction": "BUY",
                "side": "BULL",
                "cited_tw_tags": pkt["allowed_tw_tags"][:1],
                "cited_rk_tags": [],
                "key_points": ["Trend aligned"],
            },
            "debate_bear": {
                "symbol": "DE30",
                "archetype_id": pkt["archetype_id"],
                "direction": "BUY",
                "side": "BEAR",
                "cited_tw_tags": [],
                "cited_rk_tags": [],
                "key_points": ["Pullback risk"],
            },
            "debate_judge": {
                "symbol": "DE30",
                "archetype_id": pkt["archetype_id"],
                "direction": "BUY",
                "judge_decision": "APPROVE",
                "judge_tier": "HIGH",
                "cited_tw_tags": pkt["allowed_tw_tags"],
                "cited_rk_tags": [],
                "macro_tailwind_score": pkt["macro_tailwind_score"],
                "macro_risk_score": pkt["macro_risk_score"],
                "key_evidence": ["Single short point"],  # exercises <2 evidence fallback
                "rationale": "Approved HIGH tier.",
            },
        }

    def _make_gateway(role_map: dict[str, Any]) -> Any:
        gw = MagicMock()

        def _resolve(role: str, **_kwargs: Any) -> Any:
            val = role_map[role]
            client = MagicMock()
            if isinstance(val, BaseException):
                client.generate_json = AsyncMock(side_effect=val)
            else:
                client.generate_json = AsyncMock(return_value=val)
            return client

        gw.resolve_client_with_fallback = MagicMock(side_effect=_resolve)
        return gw

    # Happy path + 6h Stage-1 cache hit on second evaluation + build_analysis_payload
    runner = MacroCouncilRunner(
        settings=settings,
        model_gateway=_make_gateway(_ok_payloads()),
        analysis_data=a_port,
        macro_data=m_port,
    )
    from monika.core.risk.quant_scorecard import validate_macro_council_scorecard

    cycle_res = await runner.run_cycle(symbols=["DE30"], decision_time_utc=now, open_council_positions=0)
    assert cycle_res["status"] == "completed"
    assert len(cycle_res["approved"]) == 1
    assert validate_macro_council_scorecard(cycle_res["approved"][0]["scorecard"], min_rr_ratio=1.50)[0] is True
    assert len(cycle_res["approved"][0]["key_evidence"]) == 2
    ana_payload = MacroCouncilRunner.build_analysis_payload(cycle_res["approved"][0], generated_at=now)
    assert ana_payload["source_strategy_id"] == MACRO_COUNCIL_SLOT
    assert ana_payload["decision_source"] == MACRO_COUNCIL_SLOT

    # Cache hit on same 6h bucket + cache miss when macro scores shift + >=2 key_evidence preserved
    second = await runner.evaluate_candidate(pkt, decision_time_utc=now + timedelta(hours=1))
    assert second["approved"] is True
    shifted_pkt = {**pkt, "macro_tailwind_score": pkt["macro_tailwind_score"] + 1}
    assert (await runner.evaluate_candidate(shifted_pkt, decision_time_utc=now + timedelta(hours=1)))[
        "approved"
    ] is False

    rmap_ev2 = _ok_payloads()
    rmap_ev2["debate_judge"]["key_evidence"] = ["Evidence One", "Evidence Two"]
    r_ev2 = MacroCouncilRunner(
        settings=settings, model_gateway=_make_gateway(rmap_ev2), analysis_data=a_port, macro_data=m_port
    )
    ev2_res = await r_ev2.evaluate_candidate(pkt, decision_time_utc=now)
    assert ev2_res["approved"] is True and ev2_res["key_evidence"] == ["Evidence One", "Evidence Two"]

    # run_cycle skips non-matching symbols (pkt=None) and records rejected candidates
    rmap_rej = _ok_payloads()
    rmap_rej["debate_judge"]["judge_decision"] = "REJECT"
    r_rej = MacroCouncilRunner(
        settings=settings, model_gateway=_make_gateway(rmap_rej), analysis_data=a_port, macro_data=m_port
    )
    cyc_rej = await r_rej.run_cycle(symbols=["AAPL", "DE30"], decision_time_utc=now, open_council_positions=0)
    assert cyc_rej["candidates_scanned"] == 1 and len(cyc_rej["rejected"]) == 1

    # CAP8 reached early return
    cap_res = await runner.run_cycle(symbols=["DE30"], decision_time_utc=now, open_council_positions=8)
    assert cap_res["status"] == "cap_reached"

    # Hard veto fails closed immediately
    veto_res = await runner.evaluate_candidate({**pkt, "hard_veto": True}, decision_time_utc=now)
    assert veto_res["approved"] is False and veto_res["reason"] == "hard_veto_macro_news"

    # Every role fail-closed branch
    for fail_role, override in [
        ("stage1_fundamental", RuntimeError("429 quota")),
        ("specialist_technical", None),
        ("stage2_per_asset_primary", {**_ok_payloads()["stage2_per_asset_primary"], "proceed_to_debate": False}),
        ("stage2_per_asset_primary", {**_ok_payloads()["stage2_per_asset_primary"], "macro_risk_score": 99}),
        ("debate_bull", RuntimeError("timeout")),
        ("debate_bear", None),
        ("debate_judge", {**_ok_payloads()["debate_judge"], "cited_tw_tags": ["TW_FAKE"]}),
        ("debate_judge", {**_ok_payloads()["debate_judge"], "judge_decision": "REJECT"}),
    ]:
        rmap = _ok_payloads()
        rmap[fail_role] = override
        r_fail = MacroCouncilRunner(
            settings=settings,
            model_gateway=_make_gateway(rmap),
            analysis_data=a_port,
            macro_data=m_port,
        )
        out = await r_fail.evaluate_candidate(pkt, decision_time_utc=now)
        assert out["approved"] is False

    # CancelledError MUST propagate
    rmap_cancel = _ok_payloads()
    rmap_cancel["stage1_fundamental"] = asyncio.CancelledError()
    r_cancel = MacroCouncilRunner(
        settings=settings,
        model_gateway=_make_gateway(rmap_cancel),
        analysis_data=a_port,
        macro_data=m_port,
    )
    with pytest.raises(asyncio.CancelledError):
        await r_cancel.evaluate_candidate(pkt, decision_time_utc=now)


@pytest.mark.asyncio
async def test_dispatch_macro_council_cycle_happy_and_missing_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.analysis.council import macro_council_dispatch as disp_mod
    from monika.application.scheduler import graph_cycle_scheduler as gcs_mod

    settings = _council_settings()
    settings["trading"]["auto_execute"] = True
    now = datetime(2026, 4, 15, 16, 0, tzinfo=UTC)

    class _FakeSession:
        def __init__(self) -> None:
            self.added: list[Any] = []

        def add(self, obj: Any) -> None:
            self.added.append(obj)

        async def flush(self) -> None:
            return None

    class _TxCtx:
        def __init__(self, sess: Any) -> None:
            self._s = sess

        async def __aenter__(self) -> Any:
            return self._s

        async def __aexit__(self, *_a: Any) -> bool:
            return False

    sess = _FakeSession()
    monkeypatch.setattr(gcs_mod, "get_session", lambda: _TxCtx(sess))
    monkeypatch.setattr(
        disp_mod,
        "resolve_port",
        lambda name, _cls: MagicMock(build_edge_asset_analysis=lambda **kw: SimpleNamespace(**kw)),
    )

    # Missing data ports
    monkeypatch.setattr(disp_mod, "get_analysis_data_port", lambda _s: None)
    monkeypatch.setattr(disp_mod, "get_macro_data_port", lambda _s: None)
    monkeypatch.setattr(disp_mod, "get_memory_store_port", lambda _s: None)
    sched = SimpleNamespace(settings=settings, dry_run=True, _execution_service=None)
    res_miss = await dispatch_macro_council_cycle(sched, active_symbols=["DE30"], start=now, summary={}, cycle_id="c1")
    assert res_miss["macro_council"]["reason"] == "missing_data_ports"

    # Happy path dispatching into ExecutionService
    h1, h4, d1 = _make_uptrend_pullback_bars()
    monkeypatch.setattr(disp_mod, "get_analysis_data_port", lambda _s: _make_fake_analysis_port(h1, h4, d1))
    monkeypatch.setattr(disp_mod, "get_macro_data_port", lambda _s: _make_fake_macro_port())
    monkeypatch.setattr(
        disp_mod,
        "fetch_open_exposure_positions",
        AsyncMock(return_value=[{"symbol": "XAUUSD", "source_strategy_id": MACRO_COUNCIL_SLOT}]),
    )
    fake_exec = MagicMock()
    fake_exec.execute_analysis = AsyncMock(return_value=SimpleNamespace(executed=True, risk_approved=True))
    sched_ok = SimpleNamespace(settings=settings, dry_run=True, _execution_service=fake_exec)

    async def _fake_run_cycle(self: Any, **_kw: Any) -> dict[str, Any]:
        return {
            "status": "completed",
            "candidates_scanned": 1,
            "candidates_deliberated": 1,
            "approved": [
                {
                    "symbol": "DE30",
                    "direction": "buy",
                    "asset_class": "Indices",
                    "archetype_id": "A1_TREND_PB_BUY",
                    "entry_price": 20000.0,
                    "stop_loss": 19800.0,
                    "take_profit": 20140.0,
                    "confidence": 0.817,
                    "judge_tier": "HIGH",
                    "judge_tier_mult": 1.0,
                    "scorecard": build_macro_council_scorecard(
                        asset_class="Indices",
                        archetype_id="A1_TREND_PB_BUY",
                        direction="BUY",
                        judge_decision="APPROVE",
                        judge_tier="HIGH",
                        judge_tier_mult=1.0,
                        entry_price=20000.0,
                        stop_loss=19800.0,
                        take_profit=20140.0,
                        hard_veto=False,
                        hallucination_count=0,
                        score_drift=0,
                        ev_positive=True,
                    ),
                    "key_evidence": ["Point A", "Point B"],
                    "rationale": "Approved",
                    "trailing_override": build_macro_council_exit_override("Indices"),
                }
            ],
            "rejected": [],
        }

    monkeypatch.setattr(MacroCouncilRunner, "run_cycle", _fake_run_cycle)
    res_ok = await dispatch_macro_council_cycle(sched_ok, active_symbols=["DE30"], start=now, summary={}, cycle_id="c2")
    assert res_ok["macro_council"]["approved_count"] == 1
    assert len(res_ok["macro_council"]["executed_items"]) == 1
    assert res_ok["macro_council"]["executed_items"][0]["executed"] is True

    # auto_execute=False skips ExecutionService call
    settings_no_exec = {**settings, "trading": {**settings["trading"], "auto_execute": False}}
    sched_no = SimpleNamespace(settings=settings_no_exec, dry_run=True, _execution_service=fake_exec)
    res_no = await dispatch_macro_council_cycle(sched_no, active_symbols=["DE30"], start=now, summary={}, cycle_id="c3")
    assert res_no["macro_council"]["approved_count"] == 1 and res_no["macro_council"]["executed_items"] == []


@pytest.mark.asyncio
async def test_phase4_exits_validators_spreads_and_pit_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _council_settings()
    now = datetime(2026, 4, 20, 12, 0, tzinfo=UTC)

    # 1. Data validator & PaperFillEvaluator 35-symbol spreads
    assert is_spread_acceptable("DE30", 20000.0, 20002.0) is True
    assert is_spread_acceptable("GBPJPY", 190.00, 190.03) is True
    assert is_spread_acceptable("XAUEUR", 2150.0, 2150.8) is True
    pfe = PaperFillEvaluator(settings=settings)
    assert pfe.get_realistic_spread("DE30") > 0.5
    assert pfe.get_realistic_spread("GBPJPY") > 0.01

    # 2. PaperFillEvaluator FIXED_HORIZON_MODE (SL hit, TP hit, time-exit)
    ov = build_macro_council_exit_override("Indices")
    base_trade = SimpleNamespace(
        id=1,
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19800.0,
        take_profit=20140.0,
        initial_stop_loss=19800.0,
        initial_risk_pct=0.40,
        risk_pct=0.40,
        opened_at=now - timedelta(hours=130),
        status="open",
        accounting_status="ok",
    )
    bar_tp = BarSnapshot(
        symbol="DE30", timestamp=now - timedelta(hours=100), open=20010.0, high=20160.0, low=19990.0, close=20150.0
    )
    bar_time = BarSnapshot(symbol="DE30", timestamp=now, open=20050.0, high=20060.0, low=20010.0, close=20040.0)
    host_tp = SimpleNamespace(
        settings=settings,
        _get_store=lambda: MagicMock(),
        _get_realistic_spread=lambda _s: 2.0,
        _is_news_environment=AsyncMock(return_value=False),
        _resolve_initial_stop_loss=AsyncMock(return_value=19800.0),
        _get_bars_since_open=AsyncMock(return_value=[bar_tp]),
        _apply_trailing_sl_update=AsyncMock(),
        _sync_pending_fill=AsyncMock(),
        _close_linked_position=AsyncMock(),
    )
    res_tp, _ = await PaperFillEvaluator(host=host_tp).apply_custom_mode_paper_bar_exit(None, base_trade, ov, now)
    assert res_tp is not None and res_tp["exit_reason"] == "tp_hit"

    base_trade_t = SimpleNamespace(**{**base_trade.__dict__, "status": "open"})
    host_t = SimpleNamespace(**{**host_tp.__dict__, "_get_bars_since_open": AsyncMock(return_value=[bar_time])})
    res_time, _ = await PaperFillEvaluator(host=host_t).apply_custom_mode_paper_bar_exit(None, base_trade_t, ov, now)
    assert res_time is not None and res_time["exit_reason"] == "fixed_horizon_time_exit"

    # 3. PositionExitReviewer skips FIXED_HORIZON_MODE & macro_regime_council
    rev = PositionExitReviewer(settings=settings, per_asset_stage=None)
    pos_fh = SimpleNamespace(
        id=7, symbol="DE30", trailing_override_json=json.dumps(ov), source_strategy_id=MACRO_COUNCIL_SLOT
    )
    rev_out = await rev._review_single_position(pos_fh)
    assert rev_out["action"] == "skipped_deterministic_exit"

    # 4. TrailingStopManager fixed-horizon close even when trailing_stop.enabled=False
    from monika.application.scheduler import trailing_stop_manager as tsm_mod

    tsm_settings = {
        "trading": {
            "ai_engine": "macro_regime_council",
            "trailing_stop": {"enabled": False},
            "paper_trading": {"enabled": False},
        }
    }
    exec_svc = SimpleNamespace(
        dry_run=False,
        mt5=None,
        close_position_by_ticket=AsyncMock(return_value={"success": True}),
        get_ticket_lock=lambda _t: asyncio.Lock(),
    )
    tsm = TrailingStopManager(settings=tsm_settings, execution_service=exec_svc)
    pos_live = SimpleNamespace(
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        sl=19800.0,
        tp=20140.0,
        mt5_ticket=999,
        pair_group_id=None,
        is_paper=False,
        opened_at=now - timedelta(hours=125),
        trailing_override_json=json.dumps(ov),
    )
    fake_db_sess = MagicMock(commit=AsyncMock())
    fake_store = SimpleNamespace(
        list_kill_switch_values=AsyncMock(return_value=[]),
        list_positions_by_status=AsyncMock(return_value=[pos_live]),
        get_latest_atr_indicator=AsyncMock(return_value=50.0),
        open_tx=lambda **_kw: MagicMock(
            __aenter__=AsyncMock(return_value=fake_db_sess), __aexit__=AsyncMock(return_value=False)
        ),
    )
    monkeypatch.setattr(tsm_mod, "_trade_store", lambda: fake_store)
    monkeypatch.setattr(tsm_mod.clock, "now", lambda: now)
    tsm_res = await tsm.run_once(
        prefetched_positions=[pos_live], prefetched_mt5_positions=[{"ticket": 999, "price_current": 20050.0}]
    )
    assert tsm_res["positions_checked"] == 1
    assert len(tsm_res["adjustments"]) == 1
    assert tsm_res["adjustments"][0]["action"] == "closed"

    # 5. PreCommitGate & OutputVerifier enforce Zero-Exception >= 1.50 R:R across macro_regime_council and classics
    pcg = TradePreCommitGate(settings=settings)
    ok_mc, fails_mc = await pcg.verify_precommit(
        None,
        {
            "symbol": "DE30",
            "decision": "buy",
            "entry_price": 20000.0,
            "stop_loss": 19680.0,  # 320 risk
            "take_profit": 20480.0,  # 480 reward -> 1.50 R:R
            "order_type": "LIMIT",
            "source_strategy_id": MACRO_COUNCIL_SLOT,
            "decision_source": MACRO_COUNCIL_SLOT,
        },
        "DE30",
    )
    assert ok_mc is True and not fails_mc

    ok_std, fails_std = await pcg.verify_precommit(
        None,
        {
            "symbol": "EURUSD",
            "decision": "buy",
            "entry_price": 1.1000,
            "stop_loss": 1.0900,
            "take_profit": 1.1022,
            "order_type": "LIMIT",
            "source_strategy_id": "ai_confluence",
        },
        "EURUSD",
    )
    assert ok_std is False and any("R:R" in f for f in fails_std)

    ov_out, ov_corr = await OutputVerifier(settings=settings).verify_and_correct(
        None,
        settings,
        "DE30",
        {
            "decision": "buy",
            "entry_condition": {"price": 20000.0},
            "stop_loss": 19680.0,
            "take_profit": 20480.0,
            "confluence_score": 8,
            "priced_in_score": 2,
            "source_strategy_id": MACRO_COUNCIL_SLOT,
            "decision_source": MACRO_COUNCIL_SLOT,
        },
        {},
        MagicMock(),
        max_retries=0,
    )
    assert ov_out.get("is_verified") is True and ov_corr == []

    # 6. SubmissionBracketValidator & arbitration_concordant preserve exact >= 1.50 Council brackets
    errs: list[str] = []
    sl_out, tp_out, _, _, _ = SubmissionBracketValidator.preflight_bracket_align(
        "DE30",
        "buy",
        20000.0,
        19680.0,
        20480.0,
        100.0,
        None,
        1.50,
        0.5,
        {"source_strategy_id": MACRO_COUNCIL_SLOT, "decision_source": MACRO_COUNCIL_SLOT},
        errs,
        "",
    )
    assert not errs and sl_out == 19680.0 and tp_out == 20480.0

    # 7. OutcomeEvaluator enforces Zero-Exception 1.50 R:R for Council trades
    oe = OutcomeEvaluator(settings=settings)
    mc_trade = SimpleNamespace(
        symbol="DE30",
        direction="buy",
        entry_price=20000.0,
        stop_loss=19680.0,
        take_profit=20480.0,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        decision_source=MACRO_COUNCIL_SLOT,
    )
    valid_oe, reason_oe = await oe.simulate_risk_gate(
        mc_trade, risk_gate=SimpleNamespace(min_rr_ratio=1.5, max_spread_pips=60.0)
    )
    assert valid_oe is True, reason_oe

    # 8. PositionSynchronizer isolates hybrid Council SL hit from global trading pause
    fake_gate = SimpleNamespace(pause_trading=AsyncMock())
    sync = PositionSynchronizerComponent.__new__(PositionSynchronizerComponent)
    sync.settings = {**settings, "trading": {**settings["trading"], "auto_execute": True}}
    sync.gate = fake_gate
    from monika.application.execution.service import position_synchronizer as ps_mod

    monkeypatch.setattr(
        ps_mod, "resolve_port", lambda *_a: SimpleNamespace(count_today_sl_hits=AsyncMock(return_value=5))
    )
    monkeypatch.setattr(ps_mod, "AgentNotifier", lambda: SimpleNamespace(send_warning=AsyncMock()))
    await sync._handle_stop_loss_hit(
        None,
        SimpleNamespace(
            symbol="DE30",
            mt5_ticket=42,
            pnl=-40.0,
            source_strategy_id=MACRO_COUNCIL_SLOT,
            decision_source=MACRO_COUNCIL_SLOT,
        ),
    )
    fake_gate.pause_trading.assert_not_awaited()

    # 9. PIT Macro-Regime Council step honors quant_priority_exclusive on US500 and emits Council trade on DE30
    h1, h4, d1 = _make_uptrend_pullback_bars()
    from monika.domain.ports import analysis_repository as ar_mod, macro_data_port as md_mod

    monkeypatch.setattr(ar_mod, "get_analysis_data_port", lambda _s: _make_fake_analysis_port(h1, h4, d1))
    monkeypatch.setattr(md_mod, "get_macro_data_port", lambda _s: _make_fake_macro_port())
    fake_engine = SimpleNamespace(
        equity=10000.0,
        trades=[],
        _evaluator=None,
        _active_positions_snapshot=lambda ap, _t: list(ap.values()),
        _get_daily_pnl_for_dt=lambda _t: 0.0,
    )
    from monika.domain.risk.position_sizing import PositionSizer

    sizer = PositionSizer(settings=settings)
    active_pos = {
        "US500:index_ibs_pullback": {
            "symbol": "US500",
            "source_strategy_id": "index_ibs_pullback",
            "decision_source": "quant_rule",
            "direction": "buy",
            "volume": 0.1,
            "entry_price": 5000.0,
            "sl": 4900.0,
            "expiry": now + timedelta(hours=48),
        }
    }
    await _run_macro_council_pit_step(
        fake_engine,
        session=MagicMock(),
        symbols=["US500", "DE30"],
        current_time=now,
        active_positions=active_pos,
        cfg_settings=settings,
        cfg_sizer=sizer,
        cfg_gate=None,
    )
    assert all(t.symbol != "US500" for t in fake_engine.trades)  # quant_priority_exclusive blocked US500!
    assert any(t.symbol == "DE30" and t.source_strategy_id == MACRO_COUNCIL_SLOT for t in fake_engine.trades)

    # 10. PIT _pit_ai_runner__run_ai_confluence_step dispatch + edge branches (missing ports, cap8 full, duplicate slot, veto, invalid sizing, gate, evaluator)
    from monika.application.backtest.pit_ai_runner import _pit_ai_runner__run_ai_confluence_step

    fake_engine_gate = SimpleNamespace(
        settings=settings,
        sizer=sizer,
        gate=SimpleNamespace(check=AsyncMock(return_value=SimpleNamespace(approved=False))),
        equity=10000.0,
        trades=[],
        _evaluator=object(),
        _record_and_evaluate_trade=AsyncMock(return_value={"exit_time": now + timedelta(hours=24)}),
        _active_positions_snapshot=lambda ap, _t: list(ap.values()),
        _get_daily_pnl_for_dt=lambda _t: 0.0,
    )
    # Gate rejects DE30 via _pit_ai_runner__run_ai_confluence_step dispatch
    await _pit_ai_runner__run_ai_confluence_step(
        fake_engine_gate,
        session=MagicMock(),
        symbols=["DE30"],
        current_time=now,
        active_positions={},
    )
    assert fake_engine_gate.trades == []

    # Gate approves DE30 + evaluator records outcome + duplicate slot skipped + vetoed symbol skipped
    fake_engine_gate.gate = SimpleNamespace(check=AsyncMock(return_value=SimpleNamespace(approved=True)))
    ap_dup = {
        f"JP225:{MACRO_COUNCIL_SLOT}": {
            "symbol": "JP225",
            "source_strategy_id": MACRO_COUNCIL_SLOT,
            "decision_source": MACRO_COUNCIL_SLOT,
            "direction": "buy",
            "volume": 0.1,
            "entry_price": 38000.0,
            "sl": 37000.0,
            "expiry": now + timedelta(hours=48),
        }
    }
    await _pit_ai_runner__run_ai_confluence_step(
        fake_engine_gate,
        session=MagicMock(),
        symbols=["JP225", "UNKNOWN_SYM", "DE30"],
        current_time=now,
        active_positions=ap_dup,
    )
    assert f"DE30:{MACRO_COUNCIL_SLOT}" in ap_dup
    fake_engine_gate._record_and_evaluate_trade.assert_awaited_once()

    # Invalid sizing skipped cleanly
    bad_sizer = SimpleNamespace(
        calculate_with_session=AsyncMock(return_value=SimpleNamespace(is_valid=False, recommended_lots=0.0))
    )
    await _run_macro_council_pit_step(
        fake_engine_gate,
        session=MagicMock(),
        symbols=["DE30"],
        current_time=now,
        active_positions={},
        cfg_settings=settings,
        cfg_sizer=bad_sizer,
        cfg_gate=None,
    )

    # CAP8 full -> early return
    cap_settings = {
        **settings,
        "trading": {**settings["trading"], "risk": {**settings["trading"]["risk"], "ai_council_max_concurrent": 1}},
    }
    await _run_macro_council_pit_step(
        fake_engine_gate,
        session=MagicMock(),
        symbols=["DE30"],
        current_time=now,
        active_positions=ap_dup,
        cfg_settings=cap_settings,
        cfg_sizer=sizer,
        cfg_gate=None,
    )

    # Missing analysis/macro ports -> fail-closed early return
    monkeypatch.setattr(ar_mod, "get_analysis_data_port", lambda _s: None)
    await _run_macro_council_pit_step(
        fake_engine_gate,
        session=MagicMock(),
        symbols=["DE30"],
        current_time=now,
        active_positions={},
        cfg_settings=settings,
        cfg_sizer=sizer,
        cfg_gate=None,
    )


@pytest.mark.asyncio
async def test_macro_council_runner_role_aware_timeout_and_timeout_logging(caplog: pytest.LogCaptureFixture) -> None:
    """MacroCouncilRunner respects role max_wall_clock_seconds clamped [30, 180], explicit override, and logs TimeoutError."""
    import logging

    settings = {
        "llm": {
            "task_roles": {
                "debate_judge": {"max_wall_clock_seconds": 300.0},
                "debate_bull": {"max_wall_clock_seconds": 15.0},
                "stage1_fundamental": {"max_wall_clock_seconds": True},
            }
        }
    }
    timeout_client = SimpleNamespace(generate_json=AsyncMock(side_effect=TimeoutError()))
    gateway = SimpleNamespace(resolve_client_with_fallback=lambda _role, settings=None: timeout_client)
    runner = MacroCouncilRunner(
        settings=settings,
        model_gateway=gateway,
        analysis_data=MagicMock(),
        macro_data=MagicMock(),
    )
    assert runner.per_call_timeout_seconds == 90.0
    assert runner._resolve_role_timeout("debate_judge") == 180.0
    assert runner._resolve_role_timeout("debate_bull") == 30.0
    assert runner._resolve_role_timeout("stage1_fundamental") == 90.0
    assert runner._resolve_role_timeout("unknown_role") == 90.0

    explicit_runner = MacroCouncilRunner(
        settings=settings,
        model_gateway=gateway,
        analysis_data=MagicMock(),
        macro_data=MagicMock(),
        per_call_timeout_seconds=12.0,
    )
    assert explicit_runner._resolve_role_timeout("debate_judge") == 12.0

    with caplog.at_level(logging.WARNING, logger="TradingAgent.MacroCouncilRunner"):
        res = await runner._invoke_role_json("debate_judge", "sys", "usr", {"type": "object"})
    assert res is None
    assert any("TimeoutError (exceeded 180s)" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_macro_council_execution_preflight_allows_verified_scorecard_and_blocks_legacy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verified macro_regime_council (confluence_score=None) passes analysis_preflight; legacy LLM without score still fails closed."""
    from monika.application.execution.service.executors import (
        _analysis_preflight_sizing as sizing_mod,
        analysis_preflight as preflight_mod,
    )
    from monika.domain.risk.position_sizing import SizingResult

    now = datetime(2026, 11, 30, 12, 14, tzinfo=UTC)
    scorecard = build_macro_council_scorecard(
        asset_class="Indices",
        archetype_id="A1_TREND_PB_BUY",
        direction="BUY",
        judge_decision="EXECUTE",
        judge_tier="HIGH",
        judge_tier_mult=1.0,
        entry_price=38500.0,
        stop_loss=38100.0,
        take_profit=39400.0,
        hard_veto=False,
        hallucination_count=0,
        score_drift=0,
        ev_positive=True,
    )
    council_ana = SimpleNamespace(
        id=2813,
        symbol="JP225",
        decision="buy",
        confidence=0.817,
        confluence_score=None,
        priced_in_score=None,
        decision_source=MACRO_COUNCIL_SLOT,
        source_strategy_id=MACRO_COUNCIL_SLOT,
        entry_zone=json.dumps({"type": "market", "price": 38500.0}),
        price_at_analysis=38500.0,
        stop_loss=38100.0,
        take_profit=39400.0,
        generated_at=now,
        confluence_factors_json=json.dumps({"macro_council_scorecard": scorecard}),
    )
    fake_sizing = SizingResult(
        symbol="JP225",
        direction="buy",
        entry_price=38500.0,
        stop_loss=38100.0,
        take_profit=39400.0,
        account_equity=10000.0,
        risk_percent=0.4,
        risk_amount_usd=40.0,
        sl_distance_price=400.0,
        sl_distance_pips=40.0,
        pip_value_per_lot=10.0,
        raw_lots=0.1,
        recommended_lots=0.1,
        rr_ratio=2.25,
        is_valid=True,
    )
    fake_verdict = SimpleNamespace(approved=True, checks_passed=["ok"], checks_failed=[], rejection_reasons=[])

    class _Host(preflight_mod.AnalysisPreflightComponent):
        def __init__(self) -> None:
            self.settings = {
                "trading": {"risk": {"min_verifiable_confluence": 4, "confluence_verifier_enabled": True}},
                "adversarial_check": {"enabled": True},
            }
            self.risk_gate = SimpleNamespace(evaluate=AsyncMock(return_value=fake_verdict))
            self.sizer = SimpleNamespace(calculate_with_session=AsyncMock(return_value=fake_sizing))
            self.mt5 = SimpleNamespace(get_current_price=AsyncMock(return_value={"ask": 38500.0, "bid": 38495.0}))
            self.paper_trading = True

    host = _Host()
    monkeypatch.setattr(preflight_mod, "run_preflight_eligibility_checks", AsyncMock(return_value=None))
    monkeypatch.setattr(
        preflight_mod,
        "run_preflight_entry_and_sizing",
        AsyncMock(
            return_value=(
                None,
                sizing_mod.PreflightSizingOutcome(
                    sizing=fake_sizing,
                    verdict=fake_verdict,
                    is_edge_signal=False,
                    current_price=38500.0,
                    order_type="MARKET",
                    entry_price=38500.0,
                    sl_price=38100.0,
                    tp_price=39100.0,
                    account_equity=10000.0,
                    is_council_signal=True,
                ),
            )
        ),
    )
    monkeypatch.setattr(
        preflight_mod,
        "resolve_port",
        lambda *_a, **_kw: MagicMock(get_config_value=AsyncMock(return_value=None)),
    )

    # 1) Verified macro_regime_council MUST pass preflight without hitting min_verifiable_confluence or legacy adversarial check
    fail_res, ctx = await host._validate_analysis_preflight(
        session=MagicMock(),
        analysis=council_ana,
        account_equity=10000.0,
        is_post_release=False,
    )
    assert fail_res is None and ctx is not None

    # 2) Unverified macro_regime_council (missing macro_council_scorecard) MUST still fail closed
    unverified_ana = SimpleNamespace(**{**council_ana.__dict__, "confluence_factors_json": "{}"})
    fail_unver, ctx_unver = await host._validate_analysis_preflight(
        session=MagicMock(),
        analysis=unverified_ana,
        account_equity=10000.0,
        is_post_release=False,
    )
    assert fail_unver is not None and ctx_unver is None
    assert "insufficient_confluence" in fail_unver.risk_checks_failed

    # 3) Direct run_preflight_entry_and_sizing sets is_council_signal=True and passes scorecard validation
    from contextlib import asynccontextmanager
    from monika.application.execution.service import order_executor as oe_mod

    @asynccontextmanager
    async def _fake_lock(_session: Any, **_kw: Any):
        yield True

    monkeypatch.setattr(oe_mod, "transactional_advisory_lock", _fake_lock)
    order_store = SimpleNamespace(
        get_config_value=AsyncMock(return_value=None),
        get_latest_vix_close=AsyncMock(return_value=15.0),
    )
    host.dry_run = True
    host._get_current_price = AsyncMock(return_value=(38500.0, False, 1.0))
    host.gate = SimpleNamespace(check=AsyncMock(return_value=fake_verdict))
    s_fail, s_out = await sizing_mod.run_preflight_entry_and_sizing(
        host,
        session=MagicMock(),
        analysis=council_ana,
        start=now,
        symbol="JP225",
        decision="buy",
        account_equity=10000.0,
        order_store=order_store,
    )
    assert s_fail is None and s_out is not None and s_out.is_council_signal is True


@pytest.mark.asyncio
async def test_macro_council_dispatch_commits_cycle_performance_and_timeout_thinking_tiers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """dispatch_macro_council_cycle awaits commit_tx; _resolve_role_timeout honors per_model_timeout_seconds and thinking tiers."""
    from monika.application.analysis.council import macro_council_dispatch as disp_mod
    from monika.application.scheduler import graph_cycle_scheduler as gcs_mod

    # 1) _resolve_role_timeout: per_model_timeout_seconds + thinking xhigh/high fallbacks
    timeout_settings = {
        "llm": {
            "task_roles": {
                "stage1_fundamental": {"per_model_timeout_seconds": 600.0, "thinking": "xhigh"},
                "debate_judge": {"thinking": "xhigh"},
                "debate_bull": {"thinking": "high"},
                "debate_bear": {"thinking": "medium"},
            }
        }
    }
    runner = MacroCouncilRunner(
        settings=timeout_settings,
        model_gateway=MagicMock(),
        analysis_data=MagicMock(),
        macro_data=MagicMock(),
    )
    assert runner._resolve_role_timeout("stage1_fundamental") == 180.0
    assert runner._resolve_role_timeout("debate_judge") == 180.0
    assert runner._resolve_role_timeout("debate_bull") == 120.0
    assert runner._resolve_role_timeout("debate_bear") == 90.0

    # 2) dispatch_macro_council_cycle awaits commit_tx on real async cycle_store
    class _FakeSess:
        def add(self, _o: Any) -> None:
            return None

        async def flush(self) -> None:
            return None

    class _Tx:
        async def __aenter__(self) -> Any:
            return _FakeSess()

        async def __aexit__(self, *_a: Any) -> bool:
            return False

    committed: list[Any] = []
    recorded: list[dict[str, Any]] = []

    class _AsyncCycleStore:
        def add_cycle_performance(self, *, record: dict[str, Any], tx: Any) -> None:
            recorded.append(dict(record))

        async def commit_tx(self, *, tx: Any) -> None:
            committed.append(tx)

    cycle_store = _AsyncCycleStore()
    monkeypatch.setattr(gcs_mod, "get_session", lambda: _Tx())
    monkeypatch.setattr(
        disp_mod,
        "resolve_port",
        lambda name, _cls: cycle_store if name == "scheduler_cycle_store" else MagicMock(),
    )
    h1, h4, d1 = _make_uptrend_pullback_bars()
    monkeypatch.setattr(disp_mod, "get_analysis_data_port", lambda _s: _make_fake_analysis_port(h1, h4, d1))
    monkeypatch.setattr(disp_mod, "get_macro_data_port", lambda _s: _make_fake_macro_port())
    monkeypatch.setattr(disp_mod, "get_memory_store_port", lambda _s: None)
    monkeypatch.setattr(disp_mod, "fetch_open_exposure_positions", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        MacroCouncilRunner,
        "run_cycle",
        AsyncMock(return_value={"status": "completed", "candidates_scanned": 0, "approved": [], "rejected": []}),
    )

    sched = SimpleNamespace(settings=_council_settings(), dry_run=True, _execution_service=None)
    await dispatch_macro_council_cycle(
        sched,
        active_symbols=[],
        start=datetime(2026, 11, 30, 16, 26, tzinfo=UTC),
        summary={},
        cycle_id="commit-check-1",
    )
    assert len(recorded) == 1
    assert len(committed) == 1


@pytest.mark.asyncio
async def test_macro_council_pit_step_uses_calculate_with_session_and_applies_regime_multiplier(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """PIT Macro-Regime Council step awaits calculate_with_session, passes as_of/vix/ceiling, and scales by regime."""
    import logging

    from monika.domain.ports import (
        analysis_repository as ar_mod,
        get_default_regime_classifier,
        macro_data_port as md_mod,
        register_regime_classifier,
    )
    from monika.domain.risk.position_sizing import PositionSizer

    settings = _council_settings()
    now = datetime(2026, 4, 20, 12, 0, tzinfo=UTC)
    h1, h4, d1 = _make_uptrend_pullback_bars()
    monkeypatch.setattr(ar_mod, "get_analysis_data_port", lambda _s: _make_fake_analysis_port(h1, h4, d1))
    monkeypatch.setattr(md_mod, "get_macro_data_port", lambda _s: _make_fake_macro_port())

    orig_classifier = get_default_regime_classifier()
    active_mult = 1.0

    async def _regime_stub(_session: Any, _symbol: str, _cfg: Any, as_of: Any = None) -> dict[str, Any]:
        assert as_of == now
        return {
            "regime": "RANGE" if active_mult < 1.0 else "TREND",
            "size_multiplier": active_mult,
            "composite_quality": 0.5,
        }

    try:
        register_regime_classifier(_regime_stub)

        async def _run_once(mult: float) -> tuple[float, list[dict[str, Any]]]:
            nonlocal active_mult
            active_mult = mult
            sizer = PositionSizer(settings=settings)
            captured_calls: list[dict[str, Any]] = []
            orig_calc_session = sizer.calculate_with_session

            async def _spy_calc_with_session(**kw: Any) -> Any:
                captured_calls.append(dict(kw))
                return await orig_calc_session(**kw)

            def _forbid_sync_calc(*_a: Any, **_kw: Any) -> Any:
                raise AssertionError("PIT Macro-Regime Council must not call sync calculate()")

            monkeypatch.setattr(sizer, "calculate_with_session", _spy_calc_with_session)
            monkeypatch.setattr(sizer, "calculate", _forbid_sync_calc)

            eng = SimpleNamespace(
                equity=25000.0,
                trades=[],
                _evaluator=None,
                _active_positions_snapshot=lambda ap, _t: list(ap.values()),
                _get_daily_pnl_for_dt=lambda _t: 0.0,
            )
            await _run_macro_council_pit_step(
                eng,
                session=MagicMock(),
                symbols=["DE30"],
                current_time=now,
                active_positions={},
                cfg_settings=settings,
                cfg_sizer=sizer,
                cfg_gate=None,
            )
            assert len(eng.trades) == 1
            return float(eng.trades[0].executed_lots), captured_calls

        with caplog.at_level(logging.WARNING, logger="monika.domain.risk.position_sizing"):
            caplog.clear()
            lots_trend, calls_trend = await _run_once(1.0)
            lots_chop, calls_chop = await _run_once(0.40)

        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
        assert len(calls_trend) == 1 and len(calls_chop) == 1
        assert calls_trend[0]["as_of"] == now
        assert calls_trend[0]["vix_level"] == pytest.approx(15.0)
        assert calls_trend[0]["enforce_risk_ceiling"] is True
        assert calls_trend[0]["is_backtest"] is True
        assert 0.0 < lots_chop < lots_trend
        assert lots_chop <= lots_trend * 0.45
    finally:
        register_regime_classifier(orig_classifier)
