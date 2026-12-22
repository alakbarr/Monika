"""Unit tests closing strategy_profiles, 3-frame, forecast-veto, and vol-shock branches in _timesfm_sizing."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.domain.risk import _timesfm_sizing as ts


def test_extract_rule_override_variants() -> None:
    assert ts._extract_rule_override({}, None) is None
    assert ts._extract_rule_override({"strategy_profiles": "bad"}, "s1") is None
    assert ts._extract_rule_override({"strategy_profiles": {"s1": {"mode": "neutral"}}}, "s1") == {"mode": "neutral"}
    assert ts._extract_rule_override(
        {"strategy_profiles": {"s1": SimpleNamespace(model_dump=lambda: {"mode": "metals_vol_gate"})}}, "s1"
    ) == {"mode": "metals_vol_gate"}
    assert (
        ts._extract_rule_override({"strategy_profiles": {"s1": SimpleNamespace(model_dump=lambda: "not_dict")}}, "s1")
        is None
    )
    assert ts._extract_rule_override({"strategy_profiles": {"s1": 123}}, "s1") is None


@pytest.mark.asyncio
async def test_apply_timesfm_sizing_multiplier_3frame_forecast_and_vol_shock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.domain import ports as ports_mod

    # 1. equity_intraday_gap_fade clamped risk_multiplier + dynamic_risk_scaling=False cap at 1.0
    settings = {
        "timesfm": {
            "enabled": True,
            "sizing": {
                "enabled": True,
                "allow_bounded_boost": False,
                "hard_single_trade_cap_pct": 3.5,
                "strategy_profiles": {
                    "metals_donchian_trend": SimpleNamespace(model_dump=lambda: {"mode": "metals_vol_gate"})
                },
            },
            "vol_shock": {"enabled": True, "benchmark_symbols": ["US500"]},
        }
    }
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: None)
    rp, rc = await ts.apply_timesfm_sizing_multiplier(
        None,
        "AAPL",
        "buy",
        100.0,
        1.0,
        2.0,
        {"dynamic_risk_scaling": False},
        settings,
        None,
        True,
        source_strategy_id="equity_intraday_gap_fade",
        timesfm_meta={"risk_multiplier": 1.4},
    )
    assert rp == 1.0 and rc == 2.0

    # 2. allow_bounded_boost=True raises ceiling up to hard cap
    settings["timesfm"]["sizing"]["allow_bounded_boost"] = True
    rp, rc = await ts.apply_timesfm_sizing_multiplier(
        None,
        "AAPL",
        "buy",
        100.0,
        1.0,
        2.0,
        {"dynamic_risk_scaling": False},
        settings,
        None,
        True,
        source_strategy_id="equity_intraday_gap_fade",
        timesfm_meta={"risk_multiplier": 1.2},
    )
    assert rp == pytest.approx(1.2) and rc == pytest.approx(2.4)

    # 3. 3-frame meta: veto, clamped when allow_bounded_boost=False, boosted when True
    rp, rc = await ts.apply_timesfm_sizing_multiplier(
        None,
        "AAPL",
        "buy",
        100.0,
        1.0,
        2.0,
        {"dynamic_risk_scaling": False},
        settings,
        None,
        True,
        source_strategy_id="connors_rsi2_equity",
        timesfm_meta={"3frame": {"dt_ens3": 2.5, "d1_ens3": 0.0, "vr_ens2": 1.0, "clean_sota_score": 0.0}},
    )
    assert rp == 0.0

    settings["timesfm"]["sizing"]["allow_bounded_boost"] = False
    rp, rc = await ts.apply_timesfm_sizing_multiplier(
        None,
        "AAPL",
        "buy",
        100.0,
        1.0,
        2.0,
        {"dynamic_risk_scaling": False},
        settings,
        None,
        True,
        source_strategy_id="connors_rsi2_equity",
        timesfm_meta={"3frame": {"dt_ens3": 1.0, "d1_ens3": -0.1, "vr_ens2": 1.0, "clean_sota_score": 0.5}},
    )
    assert rp == 1.0 and rc == 2.0

    settings["timesfm"]["sizing"]["allow_bounded_boost"] = True
    rp, rc = await ts.apply_timesfm_sizing_multiplier(
        None,
        "AAPL",
        "buy",
        100.0,
        1.0,
        2.0,
        {"dynamic_risk_scaling": False},
        settings,
        None,
        True,
        source_strategy_id="connors_rsi2_equity",
        timesfm_meta={"3frame": {"dt_ens3": 1.0, "d1_ens3": -0.1, "vr_ens2": 1.0, "clean_sota_score": 0.5}},
    )
    assert rp == pytest.approx(1.25) and rc == pytest.approx(2.5)

    # 4. london_gold_breakout neutral fast-path
    rp, rc = await ts.apply_timesfm_sizing_multiplier(
        None,
        "XAUUSD",
        "buy",
        2500.0,
        1.0,
        2.0,
        {},
        settings,
        None,
        True,
        source_strategy_id="london_gold_breakout",
    )
    assert rp == 1.0

    # 5. Forecast provider strategy sizing: veto, boost, non-boost clamp
    provider_veto = SimpleNamespace(
        get_latest_timesfm_forecast=AsyncMock(
            return_value={
                "is_fallback": False,
                "volatility_expansion_ratio": float("nan"),
                "sota_meta": {"horizon_matched_vol_ratio": float("nan")},
            }
        )
    )
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: provider_veto)
    rp, _ = await ts.apply_timesfm_sizing_multiplier(
        None,
        "XAUUSD",
        "buy",
        2500.0,
        1.0,
        2.0,
        {},
        settings,
        None,
        True,
        source_strategy_id="metals_donchian_trend",
    )
    assert rp == 0.0

    provider_boost = SimpleNamespace(
        get_latest_timesfm_forecast=AsyncMock(
            return_value={
                "is_fallback": False,
                "volatility_expansion_ratio": 1.5,
                "sota_meta": {"horizon_matched_vol_ratio": 1.5},
            }
        )
    )
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: provider_boost)
    settings["timesfm"]["sizing"]["allow_bounded_boost"] = False
    rp, _ = await ts.apply_timesfm_sizing_multiplier(
        None,
        "XAUUSD",
        "buy",
        2500.0,
        1.0,
        2.0,
        {"dynamic_risk_scaling": False},
        settings,
        None,
        True,
        source_strategy_id="metals_donchian_trend",
    )
    assert rp == 1.0

    settings["timesfm"]["sizing"]["allow_bounded_boost"] = True
    rp, rc = await ts.apply_timesfm_sizing_multiplier(
        None,
        "XAUUSD",
        "buy",
        2500.0,
        1.0,
        2.0,
        {"dynamic_risk_scaling": False},
        settings,
        None,
        True,
        source_strategy_id="metals_donchian_trend",
    )
    assert rp > 1.0 and rc is not None and rc > 2.0

    # 6. Unknown strategy + skew multiplier + exception paths (PIT debug & live warning) + ceiling clamp
    fake_calc = SimpleNamespace(
        calculate_skew_from_quantiles=lambda *_a, **_k: {"bias": "bull", "skew_ratio": 1.5},
        get_sizing_multiplier=lambda *_a, **_k: 1.2,
    )
    provider_skew = SimpleNamespace(
        get_latest_timesfm_forecast=AsyncMock(
            return_value={
                "is_fallback": False,
                "volatility_expansion_ratio": 1.0,
                "quantiles": {"q50": [101.0]},
            }
        )
    )
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: provider_skew)
    monkeypatch.setattr(ports_mod, "get_default_timesfm_alpha_calculator", lambda: fake_calc)
    rp, rc = await ts.apply_timesfm_sizing_multiplier(
        None,
        "EURUSD",
        "buy",
        1.1,
        1.0,
        1.1,
        {"dynamic_risk_scaling": True},
        settings,
        None,
        True,
        source_strategy_id="custom_unknown",
    )
    assert rp == pytest.approx(1.2) and rc is not None and rc > 1.1

    # Exception paths: as_of set (PIT) vs None (live) + final risk_pct > risk_ceiling clamp
    provider_err = SimpleNamespace(get_latest_timesfm_forecast=AsyncMock(side_effect=RuntimeError("db fail")))
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: provider_err)
    rp_pit, _ = await ts.apply_timesfm_sizing_multiplier(
        None,
        "EURUSD",
        "buy",
        1.1,
        2.5,
        1.5,
        {},
        settings,
        datetime(2026, 8, 1, tzinfo=timezone.utc),
        True,
        source_strategy_id="custom_unknown",
    )
    assert rp_pit == 1.5
    rp_live, _ = await ts.apply_timesfm_sizing_multiplier(
        None,
        "EURUSD",
        "buy",
        1.1,
        1.0,
        2.0,
        {},
        settings,
        None,
        True,
        source_strategy_id="custom_unknown",
    )
    assert rp_live == 1.0

    # 7. High vol-shock benchmark triggers throttle; non-dict/fallback/non-finite benchmark ignored; high dispersion
    shock_settings = {
        "timesfm": {
            "enabled": True,
            "sizing": {"enabled": True, "extreme_vol_ratio_threshold": 1.4, "extreme_vol_multiplier": 0.75},
            "vol_shock": {
                "enabled": True,
                "benchmark_symbols": ["US500", "US30", "US100", "XAUUSD"],
                "median_vol_ratio_threshold": 1.15,
                "max_vol_ratio_threshold": 1.35,
                "heat_throttle_multiplier": 0.6,
            },
        }
    }
    responses = {
        "EURUSD": {"is_fallback": False, "volatility_expansion_ratio": 1.8, "quantiles": {}},
        "US500": {"is_fallback": False, "volatility_expansion_ratio": 2.2},
        "US30": {"is_fallback": False, "volatility_expansion_ratio": 1.8},
        "US100": {"is_fallback": True, "volatility_expansion_ratio": 2.5},
        "XAUUSD": {"is_fallback": False, "volatility_expansion_ratio": float("nan")},
    }
    provider_shock = SimpleNamespace(
        get_latest_timesfm_forecast=AsyncMock(side_effect=lambda **kw: responses.get(kw["symbol"]))
    )
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: provider_shock)
    rp_shock, _ = await ts.apply_timesfm_sizing_multiplier(
        None, "EURUSD", "buy", 1.1, 1.0, 2.0, {}, shock_settings, None, True, source_strategy_id="custom_unknown"
    )
    assert rp_shock < 0.75

    # 8. Deterministic quant fast-return when sizing disabled; non-finite/zero risk_multiplier veto
    assert await ts.apply_timesfm_sizing_multiplier(
        None,
        "EURUSD",
        "buy",
        1.1,
        1.0,
        2.0,
        {},
        {"timesfm": {"sizing": {"enabled": False}}},
        None,
        True,
        deterministic_quant=True,
    ) == (1.0, 2.0)
    assert await ts.apply_timesfm_sizing_multiplier(
        None,
        "EURUSD",
        "buy",
        1.1,
        1.0,
        2.0,
        {},
        settings,
        None,
        True,
        timesfm_meta={"risk_multiplier": 0.0},
    ) == (0.0, 2.0)
