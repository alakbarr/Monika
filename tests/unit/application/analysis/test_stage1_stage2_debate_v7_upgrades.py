"""Regression & 100% branch-coverage tests for Milestone 4A (Stage 1, Stage 2, and Debate V7 upgrades)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import importlib
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.debate import fact_sheet as fs_mod
from monika.application.analysis.debate.fact_sheet import build_fact_sheet
from monika.application.analysis.debate.investment_judge import evaluate_debate
from monika.application.analysis.debate.macro_judge import JUDGE_SCHEMA as MACRO_JUDGE_SCHEMA
from monika.application.analysis.prefetch import council_macro_context as cm_mod
from monika.application.analysis.prefetch import stage1_prefetcher as s1_mod
from monika.application.analysis.prefetch.stage1_prefetcher import Stage1DataBundler
from monika.application.analysis.prompt.prompt_agentic_builders import (
    STAGE1_PHASED_DIRECTIVE,
    build_stage1_agentic_prompt,
    build_stage2_agentic_prompt,
)
from monika.application.analysis.prompt.prompt_sections import STAGE2_TOOL_STUBS
from monika.application.analysis.schemas.brief_schemas import (
    MacroRegime,
    PricedInAssessment,
    SubmitFundamentalBriefSchema,
)
from monika.application.analysis.stages.fundamental_debate import run_macro_debate
from monika.application.analysis.stages.per_asset.context_blocks import _STAGE2_SYNERGY_AND_EXECUTION_RULES
from monika.application.analysis.tools.mixins.submission_factor_validator import SubmissionFactorValidator

djn_mod = importlib.import_module("monika.application.graph.nodes.debate.debate_judge_node")


def _ohlcv_series(n: int = 25, base: float = 2650.0, step: float = 2.0) -> list[dict[str, Any]]:
    t0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    return [
        {
            "timestamp": (t0 + timedelta(hours=i * 4)).isoformat(),
            "open": base + i * step - 0.5,
            "high": base + i * step + 3.0,
            "low": base + i * step - 2.5,
            "close": base + i * step,
            "volume": 1000,
        }
        for i in range(n)
    ]


def test_council_terminal_causal_enrichment_branches() -> None:
    # 1. Valid 2Y/10Y history + valid DXY >=6 history populates causal yield curve + dxy_regime_metrics
    data_full: dict[str, Any] = {
        "treasury_yields": {
            "yields_by_tenor": {
                # index 0 = newest, chronologically oldest -> newest yields a steepener
                "2Y": [{"yield_pct": 3.85}, {"yield_pct": 4.00}, {"yield_pct": 4.10}],
                "10Y": [{"yield_pct": 4.30}, {"yield_pct": 4.25}, {"yield_pct": 4.20}],
                "30Y": [{"yield_pct": 4.65}],
            }
        },
        "dxy": {"history": [{"record_date": f"2026-11-{i + 1:02d}", "close": 105.0 + i * 0.2} for i in range(25)]},
    }
    term: dict[str, Any] = {}
    cm_mod.enrich_stage1_terminal_causal(data_full, term)
    assert "_causal_yield_curve" in term
    assert term["_causal_yield_curve"]["regime"] == "BULL_STEEPENER"
    assert "BULL_STEEPENER" in term["treasury_curve_2s10s"]
    assert "_causal_dxy_regime" in term
    assert "polarity=" in term["dxy_regime_metrics"]

    # 2. Inverted <2 points slope + invalid DXY (<6 flat zeros) fallback branches cleanly
    data_minimal: dict[str, Any] = {
        "treasury_yields": {
            "yields_by_tenor": {
                "2Y": [{"yield_pct": 4.50}],
                "10Y": [{"yield_pct": 4.10}],
                "30Y": [],
            }
        },
        "dxy": {"history": [{"close": 0.0} for _ in range(7)]},
    }
    term_min: dict[str, Any] = {}
    cm_mod.enrich_stage1_terminal_causal(data_minimal, term_min)
    assert "Inverted Slope" in term_min["treasury_curve_2s10s"]
    assert "_causal_dxy_regime" not in term_min

    # 3. Non-mapping/empty yields fallback
    term_empty: dict[str, Any] = {}
    cm_mod.enrich_stage1_terminal_causal({"treasury_yields": None, "dxy": None}, term_empty)
    assert "Spread=N/A" in term_empty["treasury_curve_2s10s"]


@pytest.mark.asyncio
async def test_stage1_prefetcher_concurrent_fetch_errors_and_dynamic_real_yield(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        s1_mod,
        "ToolExecutor",
        lambda _s, _cfg: SimpleNamespace(
            execute=AsyncMock(
                side_effect=lambda name, _inp: (
                    {
                        "yields_by_tenor": {
                            "2Y": [{"yield_pct": 4.10}, {"yield_pct": 4.20}],
                            "10Y": [{"yield_pct": 4.35}, {"yield_pct": 4.30}],
                            "10Y_REAL": [{"yield_pct": 2.25}],
                        }
                    }
                    if name == "get_treasury_yields"
                    else (
                        {"history": [{"close": 104.0 + i * 0.1} for i in range(25)]}
                        if name == "get_dxy"
                        else {"ok": True}
                    )
                )
            )
        ),
    )
    monkeypatch.setattr(s1_mod, "compress_tool_payload", lambda d, **_kw: {"ok": bool(d)})
    monkeypatch.setattr(s1_mod, "fetch_crypto_orderbook_snapshot", AsyncMock(side_effect=RuntimeError("ext fail")))
    monkeypatch.setattr(s1_mod, "fetch_gold_physical_radar", AsyncMock(return_value=None))
    monkeypatch.setattr(s1_mod, "get_brent_crude_price", AsyncMock(return_value=74.5))
    monkeypatch.setattr(s1_mod, "get_sovereign_yield_spreads", AsyncMock(return_value={"de_us": -1.8}))

    bundler = Stage1DataBundler(None, {})
    _cjson, _sat, bundled = await bundler.prefetch_all_data()
    assert bundled["crypto_l2_depth"] == {"error": "ext fail"}
    assert bundled["brent_crude"]["brent_price"] == 74.5
    assert bundled["real_yield_context"]["gold_macro_bias"] == "DYNAMIC_DECOUPLING_WATCH"
    assert bundled["yield_curve_regime_causal"]["regime"] in {
        "BULL_STEEPENER",
        "BEAR_STEEPENER",
        "BULL_FLATTENER",
        "BEAR_FLATTENER",
        "FLAT_STABLE",
    }
    assert bundled["dxy_regime"]["valid"] is True


@pytest.mark.asyncio
async def test_fundamental_debate_injects_all_real_prefetch_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_contexts: list[str] = []

    async def _fake_bull(ctx: str, _cfg: Any) -> dict[str, Any]:
        captured_contexts.append(ctx)
        return {"thesis": "bull", "score": 7}

    async def _fake_bear(ctx: str, _cfg: Any) -> dict[str, Any]:
        return {"thesis": "bear", "score": 5}

    monkeypatch.setattr("monika.application.analysis.debate.macro_bull_analyst.run_bull_analyst", _fake_bull)
    monkeypatch.setattr("monika.application.analysis.debate.macro_bear_analyst.run_bear_analyst", _fake_bear)
    monkeypatch.setattr(
        "monika.application.analysis.debate.macro_judge.run_macro_judge",
        AsyncMock(
            return_value={
                "winner": "RISK_ON_USD_BEAR",
                "dxy_bias": "BEARISH",
                "risk_asset_bias": "BULLISH",
                "bull_arguments_score": 7,
                "bear_arguments_score": 5,
                "rationale": "ok",
            }
        ),
    )

    prefetched = {
        "_tier1_executive_macro_terminal": {"treasury_curve_2s10s": "+25bps"},
        "interest_rates": {"FED": 4.5},
        "treasury_yields": {"us10y": 4.3},
        "fedwatch": {"hold": 0.85},
        "cot_signals": {"XAUUSD": "LONG"},
        "real_yield_context": {"real_us10y_yield_pct": 1.9},
        "dxy_regime": {"usd_polarity": "USD_WEAK"},
        "gold_physical_radar": {"flow_bias": "INFLOW"},
        "brent_crude": {"brent_price": 75.0},
    }
    stage_inst = SimpleNamespace(settings={"agent_architecture": {"enable_debate": True}})
    brief = SimpleNamespace(structured_json='{"macro_regime": "MIXED"}', content_markdown="")
    await run_macro_debate(stage_inst, None, brief, prefetched_data=prefetched)
    assert captured_contexts
    ctx_used = captured_contexts[0]
    for key in (
        "INTEREST_RATES",
        "TREASURY_YIELDS",
        "FEDWATCH",
        "COT_SIGNALS",
        "REAL_YIELD_CONTEXT",
        "DXY_REGIME",
        "GOLD_PHYSICAL_RADAR",
        "BRENT_CRUDE",
    ):
        assert f"[{key}]" in ctx_used


def test_macro_judge_schema_brief_dual_horizon_and_stage2_prompts() -> None:
    # Macro judge separates safe-haven metals from equities/pro-cyclical risk assets
    assert "safe_haven_metals_bias" in MACRO_JUDGE_SCHEMA["properties"]
    assert "XAUUSD" in MACRO_JUDGE_SCHEMA["properties"]["safe_haven_metals_bias"]["description"]

    # SubmitFundamentalBriefSchema supports optional Dual-Horizon fields without breaking backward compatibility
    fb = SubmitFundamentalBriefSchema(
        macro_narrative=(
            "1. Regime mixed.\n2. Disinflation sticky.\n3. Fed patient.\n4. DXY rangebound.\n5. Risks skewed."
        ),
        priced_in_assessment=PricedInAssessment(
            dominant_driver="Fed pause",
            key_unpriced_drivers=["Services inflation surprise"],
            priced_in_score=6,
            sell_the_news_risk="medium",
            cot_positioning_percentile=55.0,
            retail_sentiment_percentile=48.0,
            fedwatch_shift_summary="25bps hold odds shifted +5% over 48h",
        ),
        strongest_counter_thesis="NFP print above 260k and Core CPI re-acceleration > 0.4% MoM reverses dovish path.",
        currency_bias={
            "USD": "neutral",
            "EUR": "neutral",
            "GBP": "neutral",
            "JPY": "neutral",
            "AUD": "neutral",
            "XAU": "bullish",
        },
        macro_regime=MacroRegime.RISK_OFF,
        risk_sentiment="risk-off",
        confidence=0.75,
        horizon_short_1_3d="Pre-NFP consolidation with tactical USD bid below 106.5.",
        horizon_medium_1_4w="Structural disinflation supporting Q1 rate cuts and lower 2Y yields.",
    )
    assert fb.horizon_short_1_3d and fb.horizon_medium_1_4w

    # Stage 1 & Stage 2 prompt builders de-contradiction & asset-class isolation
    assert "ZERO pre-fetched data" not in STAGE1_PHASED_DIRECTIVE
    s1_sys, _ = build_stage1_agentic_prompt(settings={})
    assert "Dual-Horizon" in s1_sys or "horizon_short_1_3d" in s1_sys
    assert "get_comprehensive_asset_brief" in STAGE2_TOOL_STUBS
    assert "get_technical_analysis" in STAGE2_TOOL_STUBS

    sys_fx, usr_fx = build_stage2_agentic_prompt(settings={}, symbol="EURUSD")
    sys_btc, usr_btc = build_stage2_agentic_prompt(settings={}, symbol="BTCUSD")
    sys_xau, usr_xau = build_stage2_agentic_prompt(settings={}, symbol="XAUUSD")
    # Strict KV-cache byte identity preserved across symbols in system prompt
    assert sys_fx == sys_btc == sys_xau
    assert "crypto_analysis" not in sys_fx
    assert "e.g. 0.85" not in sys_fx
    assert "Asset-Class Focus (FX/INDEX)" in usr_fx
    assert "Asset-Class Focus (CRYPTO)" in usr_btc
    assert "Asset-Class Focus (COMMODITY/METALS)" in usr_xau
    assert "blind-fade" in _STAGE2_SYNERGY_AND_EXECUTION_RULES


@pytest.mark.asyncio
async def test_submission_validator_asset_aware_vix_and_fail_closed_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_store = MagicMock(
        get_latest_fundamental_brief=AsyncMock(return_value=None),
        get_latest_cot_report=AsyncMock(return_value=None),
        get_latest_vix_close=AsyncMock(return_value=26.5),
    )
    validator = SubmissionFactorValidator(get_store=lambda: fake_store)
    ctx = SimpleNamespace(session=None, settings={})

    # VIX=26.5 passes safe-haven XAUUSD & EURUSD (limit=35.0), fails risk-on US500 & BTCUSD & XTIUSD (limit=20.0)
    err_xau: list[str] = []
    await validator.validate_external_factor_claims(ctx, "XAUUSD", "buy", ["vix_ok"], {}, err_xau)
    assert err_xau == []

    err_eur: list[str] = []
    await validator.validate_external_factor_claims(ctx, "EURUSD", "sell", ["vix_ok"], {}, err_eur)
    assert err_eur == []

    for risk_sym in ("US500", "BTCUSD", "XTIUSD", "AUDUSD"):
        errs_risk: list[str] = []
        await validator.validate_external_factor_claims(ctx, risk_sym, "buy", ["vix_ok"], {}, errs_risk)
        assert any("VIX_OK_INVALID" in e for e in errs_risk)

    # Safe-haven fails above crisis limit >= 35.0
    fake_store.get_latest_vix_close = AsyncMock(return_value=36.0)
    err_crisis: list[str] = []
    await validator.validate_external_factor_claims(ctx, "XAUUSD", "buy", ["vix_ok"], {}, err_crisis)
    assert any("VIX_OK_INVALID" in e for e in err_crisis)

    fake_store.get_latest_vix_close = AsyncMock(return_value=None)
    err_none_vix: list[str] = []
    await validator.validate_external_factor_claims(ctx, "US500", "buy", ["vix_ok"], {}, err_none_vix)
    assert err_none_vix == []

    # detect_liquidity_sweep exception FAILS CLOSED: auto-prunes -2 when above threshold, errors when below
    monkeypatch.setattr(
        "monika.application.analysis.calculators.liquidity_sweep_detector.detect_liquidity_sweep",
        AsyncMock(side_effect=RuntimeError("sweep db down")),
    )
    inp_high = {"confluence_score": 14, "effective_threshold": 10}
    factors_high = ["liquidity_sweep_confirmed", "d1_trend"]
    err_prune: list[str] = []
    await validator.validate_external_factor_claims(ctx, "EURUSD", "buy", factors_high, inp_high, err_prune)
    assert err_prune == []
    assert inp_high["confluence_score"] == 12
    assert "liquidity_sweep_confirmed" not in factors_high

    inp_low = {"confluence_score": 11, "effective_threshold": 10}
    factors_low = ["liquidity_sweep_confirmed"]
    err_block: list[str] = []
    await validator.validate_external_factor_claims(ctx, "EURUSD", "buy", factors_low, inp_low, err_block)
    assert any("LIQUIDITY_SWEEP_UNCONFIRMED" in e for e in err_block)


@pytest.mark.asyncio
async def test_debate_judge_node_forwards_tool_executor_and_fact_sheet_7_auditor_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_executors: list[Any] = []

    async def _fake_eval_debate(*_args: Any, **kwargs: Any) -> dict[str, Any]:
        seen_executors.append(kwargs.get("tool_executor"))
        if len(seen_executors) == 1:
            raise RuntimeError("transient retry test")
        return {
            "final_decision": "buy",
            "risk_multiplier": 0.85,
            "reason": "verified",
            "rebuttal_verified_by_facts": True,
        }

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _fake_sess_cm():
        yield object()

    monkeypatch.setattr(djn_mod, "evaluate_debate", _fake_eval_debate)
    monkeypatch.setattr(djn_mod, "sync_facade_patches", lambda: None)
    monkeypatch.setattr(djn_mod, "get_client_for_task", lambda _r, _s: SimpleNamespace(model="gemini-3.5-flash"))
    monkeypatch.setattr(djn_mod, "get_session", _fake_sess_cm)
    monkeypatch.setattr(
        djn_mod,
        "_graph_store",
        lambda: SimpleNamespace(get_asset_analysis=AsyncMock(return_value=None)),
    )
    monkeypatch.setattr(
        "monika.application.analysis.debate.analyst_brier_ledger.compute_analyst_brier_snapshot",
        AsyncMock(return_value={}),
    )
    monkeypatch.setattr(djn_mod, "validate_and_apply_judge_adjustments", lambda v, r, **_kw: v)
    monkeypatch.setattr(djn_mod.DecisionLogger, "log_decision", AsyncMock(return_value=None))

    state: dict[str, Any] = {
        "actionable_trades": [("XAUUSD", {"symbol": "XAUUSD", "decision": "buy", "analysis_id": 7})],
        "debate_states": {
            "XAUUSD": {
                "original_context": {"decision": "buy"},
                "verified_bull_claim": {"strength_score": 8},
                "bear_dissent": {"risk_severity": 4},
                "fact_sheet": {},
            }
        },
        "investment_verdicts": {},
    }
    cfg: dict[str, Any] = {
        "configurable": {
            "session": SimpleNamespace(),
            "scheduler": SimpleNamespace(settings={"agent_architecture": {"enable_debate": True}}),
        }
    }
    await djn_mod.debate_judge_node(state, cfg)
    assert len(seen_executors) == 2
    assert seen_executors[0] is not None and seen_executors[0] is seen_executors[1]

    # Fact sheet populates all 7 DebateEvidenceAuditor fields cleanly
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    fake_port = SimpleNamespace(
        get_latest_indicator=AsyncMock(return_value={"value_json": json.dumps({"atr": 12.0})}),
        get_active_smc_zones=AsyncMock(return_value={"fvg_zones": [], "order_blocks": []}),
        get_latest_fundamental_brief=AsyncMock(
            return_value={
                "structured_json": json.dumps(
                    {"currency_bias": {"XAU": "bullish"}, "asset_priced_in_scores": {"XAUUSD": 5}}
                ),
                "confidence": 0.8,
            }
        ),
        get_closed_positions=AsyncMock(return_value=[]),
        get_paper_trades=AsyncMock(return_value=[]),
        get_ohlcv_bars=AsyncMock(return_value=_ohlcv_series(25, base=2650.0, step=2.0)),
        get_system_config=AsyncMock(
            return_value=json.dumps({"ratios": {"XAUUSD": {"long_pct": 64.0, "short_pct": 36.0}}})
        ),
        resolve_chart_workspace_config=AsyncMock(return_value={}),
    )
    fake_macro = SimpleNamespace(
        get_latest_dxy=AsyncMock(return_value=[{"close": 106.0}, {"close": 105.5}, {"close": 105.0}]),
        get_latest_vix=AsyncMock(return_value={"close": 18.0}),
        get_economic_calendar=AsyncMock(
            return_value=[
                {"event_time": (now + timedelta(minutes=90)).isoformat()},
                {"event_time": "invalid-ts"},
            ]
        ),
    )
    monkeypatch.setattr(fs_mod, "get_analysis_data_port", lambda _s: fake_port)
    monkeypatch.setattr(fs_mod, "get_macro_data_port", lambda _s: fake_macro)
    monkeypatch.setattr(
        "monika.application.services.order_flow_service.fetch_latest_order_flow",
        AsyncMock(
            return_value=SimpleNamespace(
                mode="L1", order_book_imbalance=0.2, cvd_session_delta=10.0, cvd_divergence="NONE", vpin=0.42
            )
        ),
    )
    monkeypatch.setattr(
        "monika.application.graph.nodes.debate.helpers.inject_telemetry_reliability_into_fact_sheet",
        AsyncMock(side_effect=lambda _s, fs: fs),
    )
    monkeypatch.setattr(
        "monika.application.analysis.grounding.market_grounding.MarketGroundingEngine.build_grounding_table",
        AsyncMock(return_value="TBL"),
    )
    monkeypatch.setattr(
        "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
        AsyncMock(return_value={}),
    )
    ana_obj = SimpleNamespace(
        symbol="XAUUSD",
        decision="BUY",
        entry_zone=json.dumps({"price": 2698.0}),
        price_at_analysis=2698.0,
        stop_loss=2680.0,
        take_profit=2734.0,
        confluence_factors_json=json.dumps(["d1_trend"]),
        confluence_score=11,
        rationale="valid",
        specialist_biases_json=None,
        generated_at=now,
        spread_pips=4.5,
    )
    fs = await build_fact_sheet(object(), ana_obj)
    for k in (
        "news_blackout_4h",
        "minutes_to_event",
        "spread_ratio",
        "vpin",
        "priced_in_score",
        "distance_from_ema20_atr",
        "retail_same_side_crowding_pct",
    ):
        assert k in fs
    assert fs["news_blackout_4h"] is True
    assert fs["minutes_to_event"] == pytest.approx(90.0)
    assert fs["vpin"] == pytest.approx(0.42)
    assert fs["priced_in_score"] == 5
    assert fs["distance_from_ema20_atr"] is not None
    assert fs["retail_same_side_crowding_pct"] == pytest.approx(64.0)

    # Exercise remaining fact_sheet edge branches: naive datetime raising in cal_fn, ssr error, absent fxssi symbol
    naive_ana = SimpleNamespace(
        symbol="XAUUSD",
        decision="SELL",
        entry_zone=None,
        price_at_analysis=2698.0,
        stop_loss=2720.0,
        take_profit=2650.0,
        confluence_factors_json=None,
        confluence_score=8,
        rationale="r",
        specialist_biases_json=None,
        generated_at=datetime(2026, 12, 10, 12, 0),
    )
    fake_port.get_system_config = AsyncMock(side_effect=RuntimeError("fxssi err"))
    fake_macro.get_economic_calendar = AsyncMock(side_effect=RuntimeError("cal err"))
    monkeypatch.setattr(
        "monika.application.analysis.calculators.causal_telemetry.compute_timeframe_ssr_metrics",
        MagicMock(side_effect=RuntimeError("ssr err")),
    )
    fs_err = await build_fact_sheet(object(), naive_ana)
    assert fs_err["news_blackout_4h"] is False
    assert fs_err["retail_same_side_crowding_pct"] is None

    # Calendar datetime objects + out-of-window diff_m + valid=False ssr + missing symbol + non-numeric fxssi
    naive_dt_ana = SimpleNamespace(
        symbol="XAUUSD",
        decision="SELL",
        entry_zone=None,
        price_at_analysis=2698.0,
        stop_loss=2720.0,
        take_profit=2650.0,
        confluence_factors_json=None,
        confluence_score=8,
        rationale="r",
        specialist_biases_json=None,
        generated_at=datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
    )
    fake_macro.get_economic_calendar = AsyncMock(
        return_value=[
            {"scheduled_at": datetime(2026, 12, 10, 13, 0)},
            {"scheduled_at": datetime(2026, 12, 10, 18, 0, tzinfo=UTC)},
        ]
    )
    fake_port.get_system_config = AsyncMock(return_value="")
    await build_fact_sheet(object(), SimpleNamespace(**{**naive_dt_ana.__dict__, "generated_at": "not-dt"}))
    fake_port.get_system_config = AsyncMock(return_value=json.dumps({"ratios": {}}))
    await build_fact_sheet(object(), naive_dt_ana)
    fake_port.get_system_config = AsyncMock(return_value=json.dumps({"ratios": {"XAUUSD": {"short_pct": "bad"}}}))
    monkeypatch.setattr(
        "monika.application.analysis.calculators.causal_telemetry.compute_timeframe_ssr_metrics",
        lambda _rows: {"valid": False, "z20": None},
    )
    fs_edge = await build_fact_sheet(object(), naive_dt_ana)
    assert fs_edge["minutes_to_event"] == pytest.approx(60.0)
    assert fs_edge["distance_from_ema20_atr"] is None
    assert fs_edge["retail_same_side_crowding_pct"] is None

    # Also test InvestmentJudge damped Brier weights on zero-Brier edge (never 100x explosion)
    client = MagicMock()
    del client.classify_json
    client.default_temperature = 0.2
    client.max_tokens = 2048
    client.generate_content = AsyncMock(
        return_value='{"final_decision": "buy", "reason": "ok", "risk_multiplier": 0.8}'
    )
    res_brier = await evaluate_debate(
        client=client,
        symbol="XAUUSD",
        original_context={"decision": "BUY", "bull_brier": 0.0, "bear_brier": 0.25},
        bull_claim={"strength_score": 8},
        bear_dissent={"risk_severity": 4},
    )
    # shrunk_bull = max(0.05, 0.125/1.5=0.0833) -> weight ratio 1/0.0833 vs 1/0.25 -> ~0.75 (never 0.96 25x extreme!)
    assert 0.70 <= res_brier["brier_calibration"]["bull_weight"] <= 0.80
