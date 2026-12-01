"""Focused regression & 100% branch-coverage tests for Commit 2 analysis & debate fixes."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.calculators.confluence_direction_scorer import build_direction_confluence_scorer
from monika.application.analysis.calculators.daily_range_calculator import (
    _auto_fetch_h4_atr,
    compute_daily_range_context,
)
from monika.application.analysis.calculators.intraday_level_optimizer import _collect_zones
from monika.application.analysis.calculators.liquidity_sweep_detector import detect_liquidity_sweep
from monika.application.analysis.calculators.volume_profile import compute_anchored_vwap
from monika.application.analysis.debate.fact_sheet import build_fact_sheet
from monika.application.analysis.debate.investment_judge import _resolve_brier_score, evaluate_debate
from monika.application.analysis.prefetch.stage2_prefetcher import Stage2DataBundler
from monika.application.analysis.stages.fundamental_debate import run_macro_debate
from monika.application.analysis.stages.per_asset.runner_mixins.post_verifications import (
    PostProcessVerificationComponent,
)
from monika.application.analysis.stages.per_asset.runner_mixins.prescreen import PrescreenComponent
from tests.conftest import create_mock_async_session


def test_confluence_blocks_unanchored_inflation_and_requires_two_distinct_quant_strategies() -> None:
    naive_now = datetime(2026, 5, 10, 14, 0)  # naive as_of (London/NY overlap)

    # 1. Empty coin-flip chart: neutral RSI=50 + overlap + VIX=15 + VPIN=0.40 must NOT inflate score
    scorer_empty = build_direction_confluence_scorer(
        sweep_result={},
        quant_signals=[
            SimpleNamespace(valid=True, direction="buy", edge_strength=0.2, confidence=0.2, strategy_id="s1")
        ],
        rsi_val=50.0,
        as_of=naive_now,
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
        vix_row={"close": 15.0},
        brief=None,
        dxy_trend="neutral",
        min_rr_ratio=2.0,
        intraday_min_sl_atr_mult=1.0,
        risk_cfg={},
        adr_ctx={},
        cot_alignment_val=None,
        symbol="EURUSD",
        settings={},
        of_data={"vpin": 0.40},
        pattern_row=None,
        ws_eval_result=None,
        specialist_biases={},
        confluence_factors=["uncrowded_institutional_synergy"],
    )
    sc_buy, _, _ = scorer_empty("buy", 1.100, 1.095, 1.105)
    sc_sell, _, _ = scorer_empty("sell", 1.100, 1.105, 1.095)
    assert sc_buy == 0 and sc_sell == 0

    # 2. Single quant signal earns +2 (NOT +3), while 2 distinct concordant strategies earn +3 (+ OTE naive as_of)
    swings = [
        {"type": "swing_high", "timestamp": naive_now - timedelta(days=1), "price": 1.2000},
        {"type": "swing_low", "timestamp": naive_now - timedelta(days=2), "price": 1.0000},
    ]
    sig_a = SimpleNamespace(valid=True, direction="buy", edge_strength=0.8, confidence=0.8, strategy_id="strat_a")
    sig_b = SimpleNamespace(valid=True, direction="buy", edge_strength=0.7, confidence=0.7, strategy_id="strat_b")
    base_kwargs = dict(
        sweep_result={},
        rsi_val=None,
        as_of=naive_now,
        h4_breaks=None,
        d1_breaks=None,
        atr_val=0.005,
        fvgs=[],
        obs=[],
        sr_zones=[],
        recent_swings=swings,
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
        cot_alignment_val=None,
        symbol="EURUSD",
        settings={},
        of_data=None,
        pattern_row=None,
        ws_eval_result=None,
        specialist_biases={},
        confluence_factors=None,
    )
    sc_one, _, _ = build_direction_confluence_scorer(quant_signals=[sig_a], **base_kwargs)("buy", 1.055, 1.050, 1.060)
    sc_two, _, _ = build_direction_confluence_scorer(quant_signals=[sig_a, sig_b], **base_kwargs)(
        "buy", 1.055, 1.050, 1.060
    )
    assert sc_two == sc_one + 1


@pytest.mark.asyncio
async def test_daily_range_trims_outlier_and_h4_tr_with_prev_close(monkeypatch: pytest.MonkeyPatch) -> None:
    session = create_mock_async_session()
    now_late = datetime(2026, 5, 10, 20, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: now_late)
    monkeypatch.setattr("monika.core.primitives.clock.get_simulated_now", lambda: None)

    # 5 historical D1 bars with one massive 0.1000 outlier; trimmed ADR = 0.0100 (NOT raw avg 0.0280)
    d1_rows = [
        {"timestamp": now_late, "open": 1.100, "high": 1.102, "low": 1.099, "close": 1.101},
        {"timestamp": now_late - timedelta(days=1), "open": 1.10, "high": 1.11, "low": 1.10, "close": 1.105},
        {"timestamp": now_late - timedelta(days=2), "open": 1.10, "high": 1.11, "low": 1.10, "close": 1.105},
        {"timestamp": now_late - timedelta(days=3), "open": 1.10, "high": 1.11, "low": 1.10, "close": 1.105},
        {"timestamp": now_late - timedelta(days=4), "open": 1.10, "high": 1.11, "low": 1.10, "close": 1.105},
        {"timestamp": now_late - timedelta(days=5), "open": 1.10, "high": 1.20, "low": 1.10, "close": 1.150},
    ]
    h4_bars = [
        {"timeframe": "H4", "high": 1.106, "low": 1.102, "close": 1.105},
        {"timeframe": "H4", "high": 1.103, "low": 1.099, "close": 1.100},
    ]
    repo = SimpleNamespace(
        get_ohlcv_bars_window=AsyncMock(side_effect=[d1_rows, h4_bars, h4_bars]),
        get_ohlcv_bars=AsyncMock(return_value=[]),
        get_latest_indicator=AsyncMock(return_value=None),
    )
    with (
        patch(
            "monika.application.analysis.calculators.daily_range_calculator.get_analysis_data_port", return_value=repo
        ),
        patch("monika.application.analysis.calculators.daily_range_calculator.get_timesfm_engine", return_value=None),
    ):
        res = await compute_daily_range_context(
            session, "EURUSD", {"trading": {"risk": {"intraday_tp_max_adr_pct": 0.9}}}
        )
        assert res["session_recommendation"] == "late_session_fresh_horizon"
        assert res["adr"] == pytest.approx(0.0100)
        assert res["adr_raw_avg"] > 0.02
        # ref_adr did NOT re-inject untrimmed adr_raw_avg (0.028 * 0.9 = 0.0252)
        assert res["target_tp_max_distance"] < 0.020

        # Direct _auto_fetch_h4_atr covering numeric prev_c branch (L388-389)
        tr_atr = await _auto_fetch_h4_atr(session, "EURUSD", now_late, [])
        assert tr_atr == pytest.approx(0.006)


@pytest.mark.asyncio
async def test_level_optimizer_fallback_emits_two_extremes_and_sweep_picks_fresh_after_expired() -> None:
    session = create_mock_async_session()
    now_dt = datetime(2026, 5, 10, 16, 0, tzinfo=timezone.utc)

    # Empty SMC/SR/liq/swings -> fallback emits ONLY 2 extreme zones (not 72 raw candle levels)
    repo_opt = SimpleNamespace(
        get_active_smc_zones=AsyncMock(return_value={}),
        get_sr_zones=AsyncMock(return_value=[]),
        get_liquidity_zones=AsyncMock(return_value=[]),
        get_swing_points=AsyncMock(return_value=[]),
        get_ohlcv_bars_window=AsyncMock(
            side_effect=[
                [{"high": 1.12, "low": 1.10}, {"high": 1.15, "low": 1.09}],
                [{"high": 1.14, "low": 1.08}],
            ]
        ),
    )
    with patch(
        "monika.application.analysis.calculators.intraday_level_optimizer.get_analysis_data_port", return_value=repo_opt
    ):
        zones = await _collect_zones(session, "EURUSD", as_of=now_dt)
    assert len(zones) == 2
    assert {z["type"]: z["high"] for z in zones} == {"swing_high": 1.15, "swing_low": 1.08}

    # Expired morning sweep followed by fresh afternoon sweep -> fresh sweep wins (no premature break)
    now_dt = datetime(2026, 5, 10, 23, 0, tzinfo=timezone.utc)
    asian = [
        {"timestamp": now_dt - timedelta(hours=h), "high": 1.105, "low": 1.095, "close": 1.100, "volume": 100.0}
        for h in (22, 21, 20, 19)
    ]
    expired_sw = {
        "timestamp": now_dt - timedelta(hours=14),
        "high": 1.110,
        "low": 1.100,
        "close": 1.102,
        "volume": 150.0,
    }
    fresh_sw = {"timestamp": now_dt - timedelta(hours=3), "high": 1.102, "low": 1.090, "close": 1.097, "volume": 200.0}
    fresh_choch = {
        "timestamp": now_dt - timedelta(hours=2),
        "high": 1.1049,
        "low": 1.097,
        "close": 1.104,
        "volume": 200.0,
    }
    repo_sw = SimpleNamespace(
        get_ohlcv_bars_window=AsyncMock(side_effect=[asian, [expired_sw, fresh_sw, fresh_choch], []]),
        get_active_smc_zones=AsyncMock(return_value={}),
    )
    with patch(
        "monika.application.analysis.calculators.liquidity_sweep_detector.get_analysis_data_port", return_value=repo_sw
    ):
        sw_res = await detect_liquidity_sweep(session, "EURUSD", {}, as_of=now_dt)
    assert sw_res["sweep_detected"] is True
    assert sw_res["sweep_direction"] == "buy_side"
    assert sw_res["structure_confirmed"] is True

    # Anchored VWAP daily mode preserves daily_open_00:00 anchor name
    repo_vp = SimpleNamespace(
        get_ohlcv_bars=AsyncMock(
            return_value=[
                {"timestamp": now_dt - timedelta(hours=1), "high": 1.11, "low": 1.10, "close": 1.105, "volume": 50.0}
            ]
        )
    )
    with patch("monika.application.analysis.calculators.volume_profile.get_analysis_data_port", return_value=repo_vp):
        vp_res = await compute_anchored_vwap(session, "EURUSD", as_of=now_dt, anchor_mode="daily")
    assert vp_res["anchor"] == "daily_open_00:00"


@pytest.mark.asyncio
async def test_investment_judge_fatal_flaw_10_immune_to_rebuttal_and_brier_fallback() -> None:
    assert _resolve_brier_score({"fallback_brier": 0.18}, "primary_brier", "fallback_brier") == pytest.approx(0.18)
    assert _resolve_brier_score({"primary_brier": "not-a-float"}, "primary_brier", "fallback_brier") == pytest.approx(
        0.25
    )

    mock_client = MagicMock()
    del mock_client.classify_json
    mock_client.max_tokens = 4096
    mock_client.generate_content = AsyncMock(
        return_value=json.dumps({"final_decision": "buy", "rationale": "trying to buy", "risk_multiplier": 0.8})
    )
    verdict = await evaluate_debate(
        mock_client,
        "EURUSD",
        {"decision": "buy"},
        {"strength_score": 8},
        {"risk_severity": 10},
        bull_rebuttal={"rebuttal_strength": 9},
    )
    assert verdict["final_decision"] == "avoid"
    assert verdict["risk_multiplier"] == 0.0
    assert "FATAL FLAW OVERRIDE" in verdict["rationale"]


@pytest.mark.asyncio
async def test_post_verifications_llm_contradiction_hard_demotes_to_wait(
    db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from monika.application.analysis.validators import adjudication_verifier as av_mod
    from monika.application.analysis.validators import cross_timeframe_gate as ctf_mod
    from monika.application.analysis.validators import in_harness_grounding as ihg_mod
    from monika.application.analysis.validators import output_verifier as ov_mod

    class _Runner(PostProcessVerificationComponent):
        def __init__(self) -> None:
            self.settings = {"trading": {"auto_execute_min_confluence": 12}}
            self.mt5_client = None
            self.verification_ledger = None
            self.tool_executor = None

    runner = _Runner()
    ana = SimpleNamespace(
        id=99,
        symbol="EURUSD",
        decision="buy",
        confidence=0.80,
        entry_price=1.10,
        lot_size=0.1,
        stop_loss=1.09,
        take_profit=1.12,
        priced_in_score=3,
        confluence_score=14,
        execution_notes="",
        entry_zone=json.dumps({"price": 1.10}),
        specialist_biases_json=json.dumps({"biases": {"macro": "bearish", "technical": "bearish"}}),
        reevaluation_trigger=None,
        rationale="Initial",
    )
    with monkeypatch.context() as mp:
        mp.setattr(ov_mod.OutputVerifier, "verify_and_correct", AsyncMock(return_value=({}, [])))
        mp.setattr(ihg_mod.InHarnessGroundingValidator, "verify_grounding", staticmethod(lambda **_kw: (True, [], {})))
        mp.setattr(
            ctf_mod.CrossTimeframeConfirmationGate, "verify_htf_alignment", staticmethod(lambda **_kw: (True, "ok", {}))
        )
        mp.setattr(
            av_mod,
            "verify_adjudication",
            AsyncMock(
                return_value={"verdict": "CONTRADICTS_OWN_FRAMEWORK", "mismatch_explanation": "violates framework"}
            ),
        )
        dec, conf = await runner._post_process_analysis_verifications(
            db_session, "EURUSD", ana, "buy", 0.80, {}, SimpleNamespace(), 12, {}, {}, {}
        )
    assert dec == "wait"
    assert ana.decision == "wait"
    assert conf <= 0.35


@pytest.mark.asyncio
async def test_prescreen_fail_closed_adx_and_zero_atr_branches(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    now_dt = datetime(2026, 5, 11, 10, 0, tzinfo=timezone.utc)  # Monday 10:00 UTC

    class _FakeHaiku:
        thinking_budget = 0
        thinking_level = "none"

        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def classify_json(self, prompt: str, **_kw):
            self.prompts.append(prompt)
            return {"decision": "YES", "reason": "ok"}

    class _Runner(PrescreenComponent):
        def __init__(self, client) -> None:
            self.settings = {}
            self._prescreen_client = client
            self._last_analysis_time = {"EURUSD": now_dt - timedelta(minutes=30)}
            self.always_open_assets = {"BTCUSD"}

    for adx_json in ['{"other": 1}', '{"adx": -5.0}']:
        fake_cli = _FakeHaiku()
        runner = _Runner(fake_cli)
        port = SimpleNamespace(
            get_ohlcv_bars=AsyncMock(return_value=[{"close": 1.10}]),
            get_latest_indicator=AsyncMock(
                side_effect=[
                    {"value_json": json.dumps({"atr": 0.0})},  # L59->61 zero ATR
                    {"value_json": adx_json},  # ADX missing / negative -> fail-closed None
                ]
            ),
            get_open_positions=AsyncMock(return_value=[]),
            get_recent_analyses=AsyncMock(return_value=[]),
            get_sr_zones=AsyncMock(return_value=[]),
            get_swing_points=AsyncMock(return_value=[]),
        )
        macro_port = SimpleNamespace(
            get_latest_vix=AsyncMock(return_value={"close": 16.0}),
            get_economic_calendar=AsyncMock(return_value=[]),
        )
        with (
            patch(
                "monika.application.analysis.stages.per_asset.runner_mixins.prescreen.get_analysis_data_port",
                return_value=port,
            ),
            patch(
                "monika.application.analysis.stages.per_asset.runner_mixins.prescreen.get_macro_data_port",
                return_value=macro_port,
            ),
            patch("monika.core.primitives.clock.now", return_value=now_dt),
            patch(
                "monika.application.calibration.prescreen_calibrator.compute_prescreen_skip_quality",
                new_callable=AsyncMock,
                return_value={},
            ),
            patch(
                "monika.application.analysis.tools.tool_executor.ToolExecutor.execute",
                new_callable=AsyncMock,
                return_value={"trading_paused": False},
            ),
        ):
            ok, _ = await runner._run_prescreen(db_session, "EURUSD")
        assert ok is True
        assert "ADX: unavailable" in fake_cli.prompts[0]
        assert "Est. Spread:" in fake_cli.prompts[0]


@pytest.mark.asyncio
async def test_stage2_prefetcher_h4_list_fallback_and_fact_sheet_d1_fallback(mock_async_session, db_session) -> None:
    # 1. Stage2DataBundler list-formatted H4 bars when D1 bars are empty
    bundler = Stage2DataBundler(mock_async_session)

    async def mock_exec(tool_name, inp):
        if tool_name == "get_price_history" and inp.get("timeframe") == "H4":
            return [
                {"high": 1.12, "low": 1.10, "close": 1.105},
                {"high": 1.13, "low": 1.10, "close": 1.110},
            ]
        if tool_name == "get_price_history" and inp.get("timeframe") == "D1":
            return {"bars": []}
        return {"data": "ok"}

    bundler.executor.execute = AsyncMock(side_effect=mock_exec)
    with (
        patch(
            "monika.application.analysis.validators.core_data_validator.CoreDataValidator.validate_and_fetch_core_data",
            new_callable=AsyncMock,
            return_value=(True, {}, []),
        ),
        patch(
            "monika.application.validation.data_validator.validate_data_freshness",
            new_callable=AsyncMock,
            return_value={"ready": True, "errors": [], "warnings": []},
        ),
        patch(
            "monika.application.validation.data_validator.check_data_coherence",
            new_callable=AsyncMock,
            return_value={"coherent": True, "issues": []},
        ),
        patch(
            "monika.infrastructure.ml.timesfm_engine.TimesFMEngine.get_latest_forecast",
            new_callable=AsyncMock,
            return_value=None,
        ),
    ):
        _b, res = await bundler.fetch_bundle("EURUSD")
    assert res["dealing_range_pos"]["zone"] == "DISCOUNT_ACCUMULATION_ZONE"

    # 2. FactSheet with D1 empty -> H4 fallback with timestamps, plus D1 with timestamps
    ts1 = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    ts2 = datetime(2026, 1, 1, 4, 0, tzinfo=timezone.utc)

    class _TsPort:
        def __init__(self, include_d1: bool) -> None:
            self._include_d1 = include_d1

        async def get_latest_indicator(self, *_a, **_k):
            return None

        async def get_active_smc_zones(self, *_a, **_k):
            return {}

        async def get_latest_fundamental_brief(self, *_a, **_k):
            return None

        async def get_closed_positions(self, *_a, **_k):
            return []

        async def get_paper_trades(self, *_a, **_k):
            return []

        async def get_ohlcv_bars(self, _sym, tf, **_k):
            if tf == "D1" and not self._include_d1:
                return []
            return [
                {"timestamp": ts2, "high": 1.12, "low": 1.10, "close": 1.115},
                {"timestamp": ts1, "high": 1.11, "low": 1.09, "close": 1.100},
            ]

        async def resolve_chart_workspace_config(self, *_a, **_k):
            return {}

    ana = SimpleNamespace(
        symbol="EURUSD",
        decision="BUY",
        entry_zone=json.dumps({"price": 1.115}),
        price_at_analysis=1.115,
        stop_loss=1.105,
        take_profit=1.135,
        confluence_factors_json=None,
        confluence_score=10,
        rationale="r",
        specialist_biases_json=None,
        generated_at=ts2,
    )
    for include_d1 in (False, True):
        with (
            patch(
                "monika.application.analysis.debate.fact_sheet.get_analysis_data_port",
                return_value=_TsPort(include_d1),
            ),
            patch("monika.application.analysis.debate.fact_sheet.get_macro_data_port", return_value=None),
            patch(
                "monika.application.services.order_flow_service.fetch_latest_order_flow",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                new_callable=AsyncMock,
                return_value={},
            ),
        ):
            fs = await build_fact_sheet(db_session, ana)
        assert fs["broker_spread_pips"] == pytest.approx(1.2)
        assert fs["dealing_range_pos"] > 0.5


@pytest.mark.asyncio
async def test_fundamental_debate_backfills_neutral_usd_bias(db_session) -> None:
    brief = SimpleNamespace(
        id=1,
        confidence=0.80,
        structured_json=json.dumps({"currency_bias": {"USD": "neutral"}, "macro_narrative": "Initial"}),
        debate_bull_thesis=None,
        debate_bear_thesis=None,
        debate_winner=None,
        debate_escalation_required=False,
    )
    judge_out = {
        "winner": "BULL",
        "legacy_winner": "BULL",
        "dxy_bias": "BULLISH",
        "risk_asset_bias": "BEARISH",
        "bull_arguments_score": 8,
        "bear_arguments_score": 5,
        "escalation_required": False,
        "internal_hallucination_detected": False,
        "rationale": "Strong USD carry",
    }
    stage = SimpleNamespace(settings={"agent_architecture": {"enable_debate": True}}, tool_executor=MagicMock())
    with (
        patch(
            "monika.application.analysis.debate.macro_bull_analyst.run_bull_analyst",
            new_callable=AsyncMock,
            return_value={"thesis": "USD strong"},
        ),
        patch(
            "monika.application.analysis.debate.macro_bear_analyst.run_bear_analyst",
            new_callable=AsyncMock,
            return_value={"thesis": "USD soft"},
        ),
        patch(
            "monika.application.analysis.debate.macro_judge.run_macro_judge",
            new_callable=AsyncMock,
            return_value=judge_out,
        ),
        patch(
            "monika.application.analysis.debate.macro_debate_validator.validate_macro_judge_output",
            side_effect=lambda j, _b, _r: j,
        ),
        patch(
            "monika.application.analysis.memory.chronicle_writer.ChronicleWriter.get_condensed_chronicle_bullets",
            new_callable=AsyncMock,
            return_value="",
        ),
        patch("monika.application.analysis.stages.fundamental_debate.commit_session", new_callable=AsyncMock),
    ):
        outcome = await run_macro_debate(stage, db_session, brief)
    assert outcome["ran"] is True
    assert outcome["contradicts_usd_bias"] is False
    updated = json.loads(brief.structured_json)
    assert updated["currency_bias"]["USD"] == "bullish"
