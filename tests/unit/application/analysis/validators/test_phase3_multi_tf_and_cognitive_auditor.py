"""Phase 3 tests: Multi-TF 4-panel renderer, ZOMA S/R & pacing, Stage 1 cache, and Cognitive Auditor."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from monika.application.analysis.council.cognitive_strategy_auditor import (
    _compute_conviction_multiplier,
    _has_distinct_secondary_role,
    _invoke_role_safe,
    audit_edge_candidate,
    resolve_cognitive_track,
)
from monika.application.analysis.council.macro_council_runner import MacroCouncilRunner
from monika.application.analysis.validators.chart_visual_auditor import (
    _derive_blocking_sr_level,
    _score_chart_answers,
    audit_charts_batch,
    render_zoma_chart_png,
)
from monika.application.analysis.validators.multi_tf_chart_renderer import (
    _finite_pos_float,
    _last_finite,
    _slice_causal_df,
    render_multi_tf_chart_png,
)
from monika.core.config._schemas_platform import ZomaVisualAuditorConfig


def _make_bars(
    count: int, *, start_px: float = 2600.0, step_hours: int = 4, end_at: datetime | None = None
) -> list[dict[str, Any]]:
    base_end = end_at or datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    rows: list[dict[str, Any]] = []
    for idx in range(count):
        ts = base_end - timedelta(hours=step_hours * (count - 1 - idx))
        p = start_px + idx * 0.8 + ((-1) ** idx) * 0.4
        rows.append(
            {
                "timestamp": ts,
                "open": p,
                "high": p + 4.0,
                "low": p - 3.5,
                "close": p + 0.5,
                "volume": 1000.0 + idx * 15.0,
            }
        )
    return rows


def test_zoma_config_schema_defaults_and_overrides() -> None:
    cfg_default = ZomaVisualAuditorConfig()
    assert cfg_default.visual_conviction_sizing_mode == "shadow_telemetry"
    assert cfg_default.max_calls_per_minute is None

    cfg_soft = ZomaVisualAuditorConfig(visual_conviction_sizing_mode="soft_sizing", max_calls_per_minute=30.0)
    assert cfg_soft.visual_conviction_sizing_mode == "soft_sizing"
    assert cfg_soft.max_calls_per_minute == 30.0


def test_multi_tf_chart_renderer_causal_and_all_panels() -> None:
    assert _finite_pos_float(None) is None
    assert _finite_pos_float(True) is None
    assert _finite_pos_float("bad") is None
    assert _finite_pos_float(123.4) == 123.4
    assert _last_finite(pd.Series([float("nan")])) is None
    assert _last_finite(pd.Series([1.0, 2.5])) == 2.5

    assert _slice_causal_df(None, max_bars=10, as_of=None) is None
    assert (
        _slice_causal_df(pd.DataFrame([{"open": 1, "high": 2, "low": 0.5, "close": 1.5}]), max_bars=10, as_of=None)
        is None
    )
    assert _slice_causal_df([{"foo": 1}, {"foo": 2}], max_bars=10, as_of=None) is None

    as_of = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    # Include 270 causal D1 bars + a future bar past as_of to prove SMA200 warmup + tail slicing + zero look-ahead
    d1_bars = _make_bars(270, step_hours=24, end_at=as_of)
    d1_bars.append(
        {
            "timestamp": as_of + timedelta(days=1),
            "open": 9999.0,
            "high": 9999.0,
            "low": 9999.0,
            "close": 9999.0,
            "volume": 1.0,
        }
    )
    h4_bars = _make_bars(55, step_hours=4, end_at=as_of)
    h1_bars = _make_bars(60, step_hours=1, end_at=as_of)
    m15_bars = [
        {"timestamp": b["timestamp"], "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"]}
        for b in _make_bars(30, step_hours=1, end_at=as_of)
    ]

    b64, meta = render_multi_tf_chart_png(
        "XAUUSD",
        bars_by_tf={"D1": d1_bars, "H4": h4_bars, "H1": h1_bars, "M15": m15_bars},
        direction="BUY",
        entry_price=2640.0,
        stop_loss=2620.0,
        take_profit=2680.0,
        blocking_sr_level=2675.0,
        as_of=as_of,
        telemetry_summary={"vix": 18.2, "dxy": 103.5},
    )
    assert b64 is not None and len(b64) > 2000
    assert meta["tfs_rendered"] == ["D1", "H4", "H1", "M15"]
    assert meta["tf_telemetry"]["D1"]["bars"] == 70
    assert meta["tf_telemetry"]["D1"]["last_close"] < 5000.0
    assert meta["blocking_sr_level"] == 2675.0

    # Partial TF + SELL direction + flat zero-volume edge + missing D1 fallback panel
    b64_sell, meta_sell = render_multi_tf_chart_png(
        "BTCUSD",
        bars_by_tf={"h1": _make_bars(15, start_px=90000.0, step_hours=1, end_at=as_of)},
        direction="SELL",
        entry_price=90000.0,
        stop_loss=91500.0,
        take_profit=85000.0,
        blocking_sr_level=87000.0,
    )
    assert b64_sell is not None
    assert meta_sell["tfs_rendered"] == ["H1"]
    assert meta_sell["tf_telemetry"]["D1"]["bars"] == 0

    b64_d1_only, meta_d1 = render_multi_tf_chart_png(
        "XAUUSD",
        bars_by_tf={"D1": _make_bars(55, start_px=2600.0, step_hours=24, end_at=as_of)},
        direction="SELL",
    )
    assert b64_d1_only is not None and meta_d1["tfs_rendered"] == ["D1"]

    # Edge cases: <2 bars after cutoff, zero-volume short H4 SELL (no BB/RSI/ADX), flat bars
    after_cutoff = _make_bars(2, step_hours=24, end_at=as_of + timedelta(days=2))
    assert _slice_causal_df(after_cutoff, max_bars=10, as_of=as_of) is None

    zero_vol_short = [
        {
            "timestamp": as_of - timedelta(hours=4 * i),
            "open": 100.0,
            "high": 100.0,
            "low": 100.0,
            "close": 100.0,
            "volume": 0.0,
        }
        for i in range(6, 0, -1)
    ]
    b64_flat, meta_flat = render_multi_tf_chart_png(
        "SOLUSD",
        bars_by_tf={"H4": zero_vol_short},
        direction="SELL",
    )
    assert b64_flat is not None and meta_flat["tf_telemetry"]["H4"]["rsi14"] is None

    none_res, err_meta = render_multi_tf_chart_png("XAUUSD", bars_by_tf={"D1": [], "H4": []})
    assert none_res is None and err_meta["error"] == "insufficient_multi_tf_bars"

    # ZOMA single-TF render with <5 bars so derived S/R wall is None
    zoma_b64, _ = render_zoma_chart_png(
        _make_bars(4, start_px=100.0, step_hours=1),
        symbol="AAPL",
        direction="BUY",
        entry_price=101.0,
        stop_loss=98.0,
        take_profit=107.0,
        blocking_sr_level=None,
    )
    assert zoma_b64 is not None


@pytest.mark.asyncio
async def test_zoma_sr_derivation_soft_sizing_multi_tf_and_rpm_pacing() -> None:
    bars = _make_bars(20, start_px=100.0, step_hours=1)
    df = _slice_causal_df(bars, max_bars=20, as_of=None)
    assert df is not None
    assert _derive_blocking_sr_level(df, direction="BUY", entry_price=105.0, explicit_sr=120.0) == 120.0
    assert _derive_blocking_sr_level(df.iloc[:3], direction="BUY", entry_price=105.0, explicit_sr=None) is None
    derived_buy = _derive_blocking_sr_level(df, direction="BUY", entry_price=102.0, explicit_sr=None)
    derived_sell = _derive_blocking_sr_level(df, direction="SELL", entry_price=112.0, explicit_sr=None)
    assert derived_buy is not None and derived_buy > 102.0
    assert derived_sell is not None and derived_sell < 112.0

    # Shadow telemetry preserves 1.0 vs soft_sizing adjusts multiplier [0.75, 1.20]
    sh_low = _score_chart_answers(
        {"_noul_probs": {"c1_sr_wall": 0.1, "c1_sl_wick": 0.1, "c1_chop": 0.1}},
        prefix="c1_",
        threshold=0.65,
        advisory_mode="veto",
        down_weight_mult=0.5,
        telemetry={},
        visual_conviction_sizing_mode="shadow_telemetry",
    )
    assert sh_low["recommended_risk_multiplier"] == 1.0
    assert sh_low["shadow_visual_conviction_multiplier"] == 1.15

    soft_low = _score_chart_answers(
        {"_noul_probs": {"c1_sr_wall": 0.50, "c1_sl_wick": 0.1, "c1_chop": 0.1}},
        prefix="c1_",
        threshold=0.65,
        advisory_mode="veto",
        down_weight_mult=0.5,
        telemetry={},
        visual_conviction_sizing_mode="soft_sizing",
    )
    assert soft_low["recommended_risk_multiplier"] == 0.85

    client = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=True,
        classify_json=AsyncMock(return_value={"_noul_probs": {"c1_sr_wall": 0.1, "c1_sl_wick": 0.1, "c1_chop": 0.1}}),
    )
    mtf_items = [
        {
            "symbol": "XAUUSD",
            "direction": "BUY",
            "entry_price": 2610.0,
            "stop_loss": 2590.0,
            "take_profit": 2650.0,
            "bars_by_tf": {"D1": _make_bars(20), "H4": _make_bars(20)},
        },
        {
            "symbol": "XAGUSD",
            "direction": "BUY",
            "entry_price": 30.0,
            "stop_loss": 28.0,
            "take_profit": 34.0,
            "bars_by_tf": {"D1": _make_bars(20, start_px=29.0), "H4": _make_bars(20, start_px=29.0)},
        },
    ]
    out = await audit_charts_batch(
        mtf_items,
        vision_client=client,
        settings={
            "analysis": {
                "zoma_visual_auditor": {
                    "batch_size": 1,
                    "visual_conviction_sizing_mode": "soft_sizing",
                    "max_calls_per_minute": 60000.0,
                }
            }
        },
    )
    assert out["XAUUSD"]["recommended_risk_multiplier"] == 1.15
    assert "D1+H4" in out["XAUUSD"]["telemetry"]["timeframe"]


@pytest.mark.asyncio
async def test_macro_council_stage1_cache_per_asset_class_and_subcluster_skip_before_zoma() -> None:
    dt = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    assert MacroCouncilRunner._stage1_bucket_key(dt, "Metals") == "2026-11-20:B2:METALS"
    assert MacroCouncilRunner._stage1_bucket_key(dt, "Indices") == "2026-11-20:B2:INDICES"

    gw = MagicMock()
    cli = SimpleNamespace(
        generate_json=AsyncMock(
            return_value={
                "macro_regime": "RISK_ON",
                "cited_tw_tags": [],
                "cited_rk_tags": [],
                "macro_tailwind_score": 1,
                "macro_risk_score": 0,
                "summary": "ok",
            }
        )
    )
    gw.resolve_client_with_fallback = MagicMock(return_value=cli)
    runner = MacroCouncilRunner(
        settings={"analysis": {"zoma_visual_auditor": {"enabled": True}}},
        model_gateway=gw,
        analysis_data=MagicMock(get_ohlcv_bars=AsyncMock(return_value=[])),
        macro_data=MagicMock(),
        stage1_cache={"2026-11-19:B0:INDICES": {"macro_regime": "OLD"}},
    )
    res_ind = await runner._get_or_compute_stage1(
        {
            "macro_regime": "RISK_ON",
            "asset_class": "Indices",
            "allowed_tw_tags": [],
            "allowed_rk_tags": [],
            "macro_tailwind_score": 1,
            "macro_risk_score": 0,
        },
        dt,
    )
    res_met = await runner._get_or_compute_stage1(
        {
            "macro_regime": "RISK_ON",
            "asset_class": "Metals",
            "allowed_tw_tags": [],
            "allowed_rk_tags": [],
            "macro_tailwind_score": 1,
            "macro_risk_score": 0,
        },
        dt,
    )
    assert res_ind is not None and res_met is not None
    assert "2026-11-20:B2:INDICES" in runner._stage1_cache
    assert "2026-11-20:B2:METALS" in runner._stage1_cache
    assert "2026-11-19:B0:INDICES" not in runner._stage1_cache


@pytest.mark.asyncio
async def test_cognitive_strategy_auditor_two_track_and_full_roles() -> None:
    assert resolve_cognitive_track("connors_rsi2_equity") == "track1_text"
    assert resolve_cognitive_track("index_ibs_pullback") == "track1_text"
    assert resolve_cognitive_track("equity_intraday_gap_fade") == "track1_text"
    assert resolve_cognitive_track("metals_donchian_trend") == "track2_multimodal"
    assert resolve_cognitive_track("crypto_donchian_h4") == "track2_multimodal"

    # Gateway missing -> deterministic skip
    no_gw = await audit_edge_candidate(
        {"symbol": "AAPL", "strategy_id": "connors_rsi2_equity", "direction": "BUY"},
        model_gateway=None,
    )
    assert no_gw["status"] == "skipped_no_gateway" and no_gw["approved"] is True

    calls: list[str] = []

    class _MockCli:
        supports_vision = True

        async def classify_json(self, **_kw):
            return {
                "verdict": "APPROVE",
                "confidence": 0.85,
                "conviction_tier": "HIGH",
                "poison_or_defect_flags": [],
                "rationale": "Clean coil",
            }

        async def generate_json(self, **_kw):
            return {
                "verdict": "APPROVE",
                "confidence": 0.85,
                "conviction_tier": "HIGH",
                "poison_or_defect_flags": [],
                "rationale": "Clean verdict",
                "side": "BULL",
                "key_points": ["ok"],
                "risk_flags": [],
            }

    gw = MagicMock()

    def _resolve(role, settings=None):
        calls.append(role)
        return _MockCli()

    gw.resolve_client_with_fallback = MagicMock(side_effect=_resolve)
    settings_distinct = {
        "llm": {
            "task_roles": {
                "stage2_per_asset_primary": {"primary": "model-a"},
                "stage2_per_asset_secondary": {"primary": "model-b"},
            }
        },
        "analysis": {"zoma_visual_auditor": {"visual_conviction_sizing_mode": "soft_sizing"}},
    }
    track2_res = await audit_edge_candidate(
        {
            "symbol": "XAUUSD",
            "strategy_id": "metals_donchian_trend",
            "direction": "BUY",
            "entry_price": 2610.0,
            "stop_loss": 2580.0,
            "take_profit": 2670.0,
        },
        settings=settings_distinct,
        model_gateway=gw,
        macro_brief={"macro_regime": "RISK_ON"},
        bars_by_tf={"D1": _make_bars(20), "H4": _make_bars(20), "H1": _make_bars(20), "M15": _make_bars(20)},
    )
    assert track2_res["status"] == "audited"
    assert track2_res["track"] == "track2_multimodal"
    assert track2_res["approved"] is True
    assert track2_res["sizing_multiplier"] == 1.15
    assert set(calls) == {
        "stage2_per_asset_primary",
        "stage2_per_asset_secondary",
        "debate_bull",
        "debate_bear",
        "debate_judge",
    }

    # Track 1 VETO verdict + CAUTIOUS shadow check
    class _VetoCli:
        supports_vision = False

        async def generate_json(self, **_kw):
            return {
                "verdict": "VETO",
                "confidence": 0.45,
                "conviction_tier": "CAUTIOUS",
                "poison_or_defect_flags": ["EQ_EARN"],
                "rationale": "Earnings shock",
                "side": "BEAR",
                "key_points": ["p"],
                "risk_flags": ["r"],
            }

    gw_veto = MagicMock(resolve_client_with_fallback=MagicMock(return_value=_VetoCli()))
    veto_res = await audit_edge_candidate(
        {"symbol": "#AAPL", "strategy_id": "equity_intraday_gap_fade", "direction": "BUY"},
        settings={"analysis": {"zoma_visual_auditor": {"visual_conviction_sizing_mode": "shadow_telemetry"}}},
        model_gateway=gw_veto,
    )
    assert veto_res["track"] == "track1_text"
    assert veto_res["approved"] is False
    assert veto_res["sizing_multiplier"] == 0.0

    # Vision unsupported + gateway errors + role helpers + conviction multiplier tiers
    assert not _has_distinct_secondary_role({"llm": {"task_roles": {"stage2_per_asset_secondary": {}}}})
    assert _compute_conviction_multiplier("STANDARD", 0.70, True) == 1.0
    assert _compute_conviction_multiplier("CAUTIOUS", 0.70, True) == 0.80

    assert (
        await _invoke_role_safe(
            MagicMock(resolve_client_with_fallback=MagicMock(return_value=None)),
            "stage2_per_asset_primary",
            prompt="p",
            system="s",
            schema={},
            settings=None,
        )
        is None
    )
    assert (
        await _invoke_role_safe(
            MagicMock(resolve_client_with_fallback=MagicMock(return_value=SimpleNamespace(supports_vision=False))),
            "stage2_per_asset_primary",
            prompt="p",
            system="s",
            schema={},
            settings=None,
            blocks=[{"type": "text", "text": "x"}],
            require_vision=True,
        )
        is None
    )
    assert (
        await _invoke_role_safe(
            MagicMock(resolve_client_with_fallback=MagicMock(return_value=object())),
            "stage2_per_asset_primary",
            prompt="p",
            system="s",
            schema={},
            settings=None,
        )
        is None
    )
    assert (
        await _invoke_role_safe(
            MagicMock(
                resolve_client_with_fallback=MagicMock(
                    return_value=SimpleNamespace(generate_json=AsyncMock(side_effect=RuntimeError("boom")))
                )
            ),
            "stage2_per_asset_primary",
            prompt="p",
            system="s",
            schema={},
            settings=None,
        )
        is None
    )

    with pytest.raises(asyncio.CancelledError):
        await _invoke_role_safe(
            MagicMock(
                resolve_client_with_fallback=MagicMock(
                    return_value=SimpleNamespace(generate_json=AsyncMock(side_effect=asyncio.CancelledError()))
                )
            ),
            "stage2_per_asset_primary",
            prompt="p",
            system="s",
            schema={},
            settings=None,
        )

    gw_err = MagicMock(resolve_client_with_fallback=MagicMock(side_effect=RuntimeError("down")))
    err_res = await audit_edge_candidate(
        {"symbol": "BTCUSD", "strategy_id": "crypto_donchian_h4", "direction": "BUY"},
        model_gateway=gw_err,
        require_cognitive_approval=True,
    )
    assert err_res["status"] == "failed_closed_no_llm"
    assert err_res["approved"] is False
