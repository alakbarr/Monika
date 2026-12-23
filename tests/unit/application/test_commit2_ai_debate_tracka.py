"""Unit tests for Commit 2 Wave 2B-2: Track A, Conditional R2 Debate, Judge helpers, Scanner, Post-Nodes."""

from __future__ import annotations

import importlib
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.calculators.macro_regime_grounding import (
    TRACK_A_CHAMPION_ARCHETYPES,
    TRACK_A_EXCLUDED_ARCHETYPES,
    build_grounding_packet,
    evaluate_track_a_archetype_gate,
    normalize_track_a_archetype,
)
from monika.application.analysis.debate.analyst_brier_ledger import (
    assess_debate_groupthink,
    detect_same_model_groupthink,
)
from monika.application.analysis.debate.macro_debate_validator import (
    detect_same_model_groupthink as validator_detect_groupthink,
    validate_macro_judge_output,
)
from monika.application.analysis.stages.fundamental_debate import run_macro_debate
from monika.application.analysis.stages.per_asset.bundle_dto import Stage2Bundle
from monika.application.analysis.stages.per_asset.runner_mixins.batch_orchestrator import BatchOrchestratorComponent
from monika.application.analysis.stages.per_asset.specialist_helpers import compute_specialist_consensus_summary
from monika.application.analysis.stages.per_asset.specialist_pipeline import SpecialistPipeline
from monika.application.analysis.validators.output_verifier import OutputVerifier
from monika.application.graph.nodes.debate._judge_session_helpers import (
    JUDGE_FALLBACK_MODEL,
    JUDGE_MAX_TIMEOUT_SECONDS,
    JUDGE_MIN_MAX_TOKENS,
    PerCallToolExecutor,
    enforce_judge_client_limits,
    is_transient_or_empty_verdict,
    load_brier_snapshot_short_tx,
    resolve_judge_fallback_client,
    run_lie_detector_check,
)
from monika.application.graph.nodes.per_asset_node import per_asset_analysis_node
from monika.application.graph.nodes.plan_refinement_node import plan_refinement_node
from monika.application.graph.nodes.reflection_node import reflection_node

judge_mod = importlib.import_module("monika.application.graph.nodes.debate.debate_judge_node")
reb_mod = importlib.import_module("monika.application.graph.nodes.debate.rebuttal_node")


def _fake_open_tx(log: list[str] | None = None):
    @asynccontextmanager
    async def _cm():
        if log is not None:
            log.append("open")
        try:
            yield SimpleNamespace(id="tx")
        finally:
            if log is not None:
                log.append("close")

    return _cm


def test_track_a_archetype_gating_and_exclusions() -> None:
    assert set(TRACK_A_CHAMPION_ARCHETYPES.keys()) == {
        "A1_METALS_PB",
        "A2_METALS_BRK",
        "A4_FX_MAJORS_MACRO_TREND",
        "A5_CRYPTO_PANIC_DIP",
    }
    assert TRACK_A_EXCLUDED_ARCHETYPES == frozenset({"A3_FX_FADE", "A6_INDEX_BRK"})
    assert normalize_track_a_archetype("A1 Metals PB") == "A1_METALS_PB"
    assert normalize_track_a_archetype("A5 Crypto Panic-Dip") == "A5_CRYPTO_PANIC_DIP"

    assert evaluate_track_a_archetype_gate(symbol="XAUUSD", archetype_id="A1 Metals PB")[0] is True
    assert evaluate_track_a_archetype_gate(symbol="XAGUSD", archetype_id="A2_METALS_BRK")[0] is True
    assert evaluate_track_a_archetype_gate(symbol="EURUSD", archetype_id="A4_FX_MAJORS_MACRO_TREND")[0] is True
    assert evaluate_track_a_archetype_gate(symbol="SOLUSD", archetype_id="A5 Crypto Panic-Dip")[0] is True

    # Explicit exclusions
    assert evaluate_track_a_archetype_gate(symbol="EURUSD", archetype_id="A3 FX Fade") == (
        False,
        "excluded_archetype:A3_FX_FADE",
    )
    assert evaluate_track_a_archetype_gate(symbol="US100", archetype_id="A6 Index Brk") == (
        False,
        "excluded_archetype:A6_INDEX_BRK",
    )
    assert evaluate_track_a_archetype_gate(symbol="EURUSD", archetype_id="A9_MYSTERY")[0] is False
    assert evaluate_track_a_archetype_gate(symbol="EURJPY", archetype_id="A4_FX_MAJORS_MACRO_TREND")[0] is False

    # XAUUSD overlap guards with london_gold_breakout
    assert evaluate_track_a_archetype_gate(
        symbol="XAUUSD",
        archetype_id="A1_METALS_PB",
        london_gold_active=True,
    ) == (False, "xauusd_london_gold_breakout_overlap")
    assert evaluate_track_a_archetype_gate(
        symbol="XAUUSD",
        archetype_id="A2_METALS_BRK",
        active_quant_strategies=("london_gold_breakout",),
    ) == (False, "xauusd_london_gold_breakout_overlap")
    assert evaluate_track_a_archetype_gate(
        symbol="XAUUSD",
        archetype_id="A1_METALS_PB",
        holding_days=2.0,
    ) == (False, "xauusd_multiday_overlap_with_london_gold_breakout")


@pytest.mark.asyncio
async def test_build_grounding_packet_track_a_rejections() -> None:
    dt = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    no_call_data = SimpleNamespace(get_ohlcv_bars=AsyncMock(side_effect=AssertionError("should fail closed first")))
    assert (
        await build_grounding_packet(
            symbol="EURUSD",
            decision_time_utc=dt,
            analysis_data=no_call_data,
            macro_data=SimpleNamespace(),
            settings={},
            track_a_archetype="A3 FX Fade",
        )
        is None
    )
    assert (
        await build_grounding_packet(
            symbol="XAUUSD",
            decision_time_utc=dt,
            analysis_data=no_call_data,
            macro_data=SimpleNamespace(),
            settings={},
            london_gold_active=True,
        )
        is None
    )


def test_groupthink_family_and_thinking_depth_asymmetry() -> None:
    assert validator_detect_groupthink is detect_same_model_groupthink
    same_fam_no_asym = {
        "llm": {
            "task_roles": {
                "debate_bull": {"primary": "gemini-3.5-flash", "thinking_level": "medium"},
                "debate_bear": {"primary": "gemini-3.1-flash-lite", "thinking_level": "medium"},
                "debate_judge": {"primary": "gemini-3.5-pro", "thinking_level": "medium"},
            }
        }
    }
    res_fam = assess_debate_groupthink(same_fam_no_asym)
    assert res_fam["same_model_family"] is True
    assert res_fam["thinking_depth_asymmetry"] is False
    assert res_fam["groupthink_warning"] is True
    assert detect_same_model_groupthink(same_fam_no_asym) is True

    same_fam_with_asym = {
        "llm": {
            "task_roles": {
                "debate_bull": {"primary": "gemini-3.5-flash", "thinking_budget": 1024},
                "debate_bear": {"primary": "gemini-3.5-flash", "thinking_budget": 4096},
                "debate_judge": {"primary": "gemini-3.5-pro", "thinking_budget": 12000},
            }
        }
    }
    res_asym = assess_debate_groupthink(same_fam_with_asym)
    assert res_asym["same_model_family"] is True
    assert res_asym["thinking_depth_asymmetry"] is True
    assert res_asym["groupthink_warning"] is False
    assert detect_same_model_groupthink(same_fam_with_asym) is False

    # Validator rejects bool/NaN scores cleanly and clamps dec2_conf
    val = validate_macro_judge_output(
        {
            "bull_arguments_score": True,
            "bear_arguments_score": float("nan"),
            "dec2_conf": 0.42,
            "winner": "TIE",
        }
    )
    assert val["bull_arguments_score"] == 5
    assert val["bear_arguments_score"] == 5
    assert val["dec2_conf"] == 0.42
    val_bad = validate_macro_judge_output({"dec2_conf": "oops", "winner": "TIE"})
    assert val_bad["dec2_conf"] is None


@pytest.mark.asyncio
async def test_conditional_macro_r2_rebuttal(monkeypatch: pytest.MonkeyPatch) -> None:
    bull_mock = AsyncMock(return_value={"bull_thesis": "b", "strength_score": 6})
    bear_mock = AsyncMock(return_value={"bear_thesis": "r", "strength_score": 5})
    judge_calls: list[int] = []

    async def _judge_close(*_a, **_kw):
        judge_calls.append(1)
        if len(judge_calls) == 1:
            return {
                "bull_arguments_score": 6,
                "bear_arguments_score": 5,
                "winner": "RISK_ON_USD_BEAR",
                "dxy_bias": "BEARISH",
                "risk_asset_bias": "BULLISH",
                "rationale": "close",
            }
        return {
            "bull_arguments_score": 8,
            "bear_arguments_score": 4,
            "winner": "RISK_ON_USD_BEAR",
            "dxy_bias": "BEARISH",
            "risk_asset_bias": "BULLISH",
            "rationale": "settled",
        }

    monkeypatch.setattr("monika.application.analysis.debate.macro_bull_analyst.run_bull_analyst", bull_mock)
    monkeypatch.setattr("monika.application.analysis.debate.macro_bear_analyst.run_bear_analyst", bear_mock)
    monkeypatch.setattr("monika.application.analysis.debate.macro_judge.run_macro_judge", _judge_close)
    monkeypatch.setattr("monika.application.analysis.stages.fundamental_debate.commit_session", AsyncMock())
    monkeypatch.setattr(
        "monika.application.analysis.stages.fundamental_stage_helpers.ensure_brief_attached_and_loaded",
        AsyncMock(side_effect=lambda _s, b: b),
    )

    stage = SimpleNamespace(
        settings={"agent_architecture": {"enable_debate": True}, "trading": {}}, tool_executor=object()
    )
    brief = SimpleNamespace(
        structured_json=json.dumps({"currency_bias": {"USD": "bearish"}}), content_markdown="m", confidence=0.8
    )
    out = await run_macro_debate(stage, None, brief)
    assert out["rebuttal_ran"] is True
    assert out["rebuttal_reason"] == "close_score_gap:1"
    assert bull_mock.await_count == 2 and bear_mock.await_count == 2

    # Low dec2_conf triggers R2 even when score gap > 2
    bull_mock.reset_mock()
    bear_mock.reset_mock()
    judge_calls.clear()
    monkeypatch.setattr(
        "monika.application.analysis.debate.macro_judge.run_macro_judge",
        AsyncMock(
            return_value={
                "bull_arguments_score": 8,
                "bear_arguments_score": 3,
                "dec2_conf": 0.40,
                "winner": "RISK_ON_USD_BEAR",
                "dxy_bias": "BEARISH",
                "risk_asset_bias": "BULLISH",
            }
        ),
    )
    out_low_conf = await run_macro_debate(stage, None, brief)
    assert out_low_conf["rebuttal_ran"] is True
    assert out_low_conf["rebuttal_reason"] == "low_dec2_conf:0.40"

    # Decisive consensus skips R2
    bull_mock.reset_mock()
    bear_mock.reset_mock()
    monkeypatch.setattr(
        "monika.application.analysis.debate.macro_judge.run_macro_judge",
        AsyncMock(
            return_value={
                "bull_arguments_score": 9,
                "bear_arguments_score": 3,
                "dec2_conf": 0.85,
                "winner": "RISK_ON_USD_BEAR",
                "dxy_bias": "BEARISH",
                "risk_asset_bias": "BULLISH",
            }
        ),
    )
    out_skip = await run_macro_debate(stage, None, brief)
    assert out_skip["rebuttal_ran"] is False
    assert bull_mock.await_count == 1 and bear_mock.await_count == 1

    # Config flag disables R2
    stage_off = SimpleNamespace(
        settings={
            "agent_architecture": {"enable_debate": True},
            "trading": {"macro_conditional_rebuttal_enabled": False},
        },
        tool_executor=object(),
    )
    monkeypatch.setattr(
        "monika.application.analysis.debate.macro_judge.run_macro_judge",
        AsyncMock(
            return_value={
                "bull_arguments_score": 5,
                "bear_arguments_score": 5,
                "winner": "TIE",
                "dxy_bias": "NEUTRAL",
                "risk_asset_bias": "NEUTRAL",
            }
        ),
    )
    out_off = await run_macro_debate(stage_off, None, brief)
    assert out_off["rebuttal_ran"] is False
    assert out_off["rebuttal_reason"] == "disabled_by_config"


@pytest.mark.asyncio
async def test_judge_session_helpers_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    client = SimpleNamespace(max_tokens=4096, model="primary", thinking_level="low")
    eff_tok, eff_to = enforce_judge_client_limits(client, {"llm": {"per_turn_timeout_seconds": 300}})
    assert eff_tok == JUDGE_MIN_MAX_TOKENS
    assert client.max_tokens == JUDGE_MIN_MAX_TOKENS
    assert eff_to == JUDGE_MAX_TIMEOUT_SECONDS
    enforce_judge_client_limits(None, {})

    assert is_transient_or_empty_verdict(err=RuntimeError("503 Service Unavailable")) is True
    assert is_transient_or_empty_verdict(err=TimeoutError("late")) is True
    assert is_transient_or_empty_verdict(err=ValueError("bad schema")) is False
    assert is_transient_or_empty_verdict(verdict=None) is True
    assert is_transient_or_empty_verdict(verdict={}) is True
    assert is_transient_or_empty_verdict(verdict={"final_decision": "  "}) is True
    assert is_transient_or_empty_verdict(verdict={"final_decision": "buy"}) is False

    fb_client = SimpleNamespace(model="old", thinking_level="low", max_tokens=1024)
    got = resolve_judge_fallback_client({}, lambda role, _s: fb_client if role == "debate_judge_fallback" else None)
    assert got is fb_client
    assert fb_client.model == JUDGE_FALLBACK_MODEL
    assert fb_client.thinking_level == "high"
    assert fb_client.max_tokens == JUDGE_MIN_MAX_TOKENS
    bare_fb = SimpleNamespace()
    assert resolve_judge_fallback_client({}, lambda _r, _s: bare_fb) is bare_fb
    assert resolve_judge_fallback_client({}, lambda _r, _s: None) is None

    tx_log: list[str] = []
    exec_spy = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(
        "monika.application.graph.nodes.debate._judge_session_helpers.ToolExecutor",
        lambda session, settings, symbol: SimpleNamespace(execute=exec_spy),
    )
    per_call = PerCallToolExecutor(_fake_open_tx(tx_log), {"k": "v"}, "XAUUSD")
    assert await per_call.execute("get_dxy", {}) == {"ok": True}
    assert tx_log == ["open", "close"]

    snap_log: list[str] = []
    monkeypatch.setattr(
        "monika.application.graph.nodes.debate._judge_session_helpers.compute_analyst_brier_snapshot",
        AsyncMock(return_value={"bull_brier_score": 0.22}),
    )
    assert await load_brier_snapshot_short_tx(_fake_open_tx(snap_log), {}) == {"bull_brier_score": 0.22}
    assert snap_log == ["open", "close"]

    # Lie detector: unavailable client, clean pass, flagged, exception
    res_none = await run_lie_detector_check("EURUSD", {"final_decision": "buy"}, {}, {}, lambda **_k: None)
    assert res_none["checked"] is False and res_none["flagged"] is False

    dec_ok = SimpleNamespace(
        classify_json=AsyncMock(
            return_value={
                "contains_fabricated_or_inverted_claim": True,
                "_noul_probs": {"contains_fabricated_or_inverted_claim": 0.85},
            }
        )
    )
    res_flag = await run_lie_detector_check("EURUSD", {"final_decision": "buy"}, {}, {}, lambda **_k: dec_ok)
    assert res_flag["checked"] is True and res_flag["flagged"] is True

    dec_err = SimpleNamespace(classify_json=AsyncMock(side_effect=RuntimeError("boom")))
    res_err = await run_lie_detector_check("EURUSD", {"final_decision": "buy"}, {}, {}, lambda **_k: dec_err)
    assert res_err["checked"] is False and res_err["error"] == "boom"


@pytest.mark.asyncio
async def test_debate_judge_fallback_and_rebuttal_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    fb_cli = SimpleNamespace(model="old", thinking_level="low", max_tokens=2048)

    async def _eval(client, *_a, **_kw):
        calls.append(client)
        if len(calls) == 1:
            raise RuntimeError("503 overloaded")
        return {"final_decision": "buy", "risk_multiplier": 1.0, "reason": "ok"}

    monkeypatch.setattr(judge_mod, "evaluate_debate", _eval)
    monkeypatch.setattr(judge_mod, "get_client_for_task", lambda role, _s: fb_cli if "fallback" in role else None)
    monkeypatch.setattr(judge_mod, "get_session", _fake_open_tx())
    monkeypatch.setattr(judge_mod, "load_brier_snapshot_short_tx", AsyncMock(return_value={"bull_brier_score": 0.25}))
    monkeypatch.setattr(
        judge_mod,
        "run_lie_detector_check",
        AsyncMock(return_value={"checked": True, "flagged": True, "deception_prob": 0.95}),
    )
    monkeypatch.setattr(
        judge_mod,
        "_persist_and_finalize_single_trade",
        AsyncMock(side_effect=lambda _st, sym, _r, _d, _aid, _b, _br, _rb, _oc, _fs, v, _s: (sym, None, v)),
    )
    monkeypatch.setattr(judge_mod, "sync_facade_patches", lambda: None)

    state = {
        "actionable_trades": [("EURUSD", {"analysis_id": 1})],
        "debate_states": {
            "EURUSD": {
                "original_context": {"decision": "buy"},
                "verified_bull_claim": {"thesis": "up"},
                "bear_dissent": {"dissent": "down"},
                "fact_sheet": {},
            }
        },
        "summary": {},
    }
    cfg = {"configurable": {"scheduler": SimpleNamespace(settings={"agent_architecture": {"enable_debate": True}})}}
    out = await judge_mod.debate_judge_node(state, cfg)
    assert len(calls) == 2 and calls[1] is fb_cli
    assert out["investment_verdicts"]["EURUSD"]["final_decision"] == "avoid"
    assert out["investment_verdicts"]["EURUSD"]["lie_detector_flagged"] is True

    # Rebuttal node skips when disabled by config or decisive consensus
    monkeypatch.setattr(reb_mod, "sync_facade_patches", lambda: None)
    off_cfg = {
        "configurable": {
            "scheduler": SimpleNamespace(
                settings={
                    "agent_architecture": {"enable_debate": True},
                    "trading": {"macro_conditional_rebuttal_enabled": False},
                }
            )
        }
    }
    assert await reb_mod.rebuttal_node(state, off_cfg) == {}

    skip_state = {
        "actionable_trades": [("EURUSD", {})],
        "debate_states": {
            "EURUSD": {
                "needs_rebuttal": True,
                "bull_score": 9,
                "bear_score": 3,
                "dec2_conf": 0.9,
                "verified_bull_claim": {"x": 1},
                "bear_dissent": {"y": 1},
                "original_context": {"decision": "buy"},
            }
        },
    }
    on_cfg = {"configurable": {"scheduler": SimpleNamespace(settings={"agent_architecture": {"enable_debate": True}})}}
    monkeypatch.setattr(reb_mod, "get_client_for_task", lambda _r, _s: SimpleNamespace())
    r_out = await reb_mod.rebuttal_node(skip_state, on_cfg)
    assert r_out["debate_states"]["EURUSD"]["needs_rebuttal"] is False
    assert "decisive_consensus" in r_out["debate_states"]["EURUSD"]["rebuttal_skipped_reason"]


@pytest.mark.asyncio
async def test_scanner_stage2_prescreen_and_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    orch = BatchOrchestratorComponent.__new__(BatchOrchestratorComponent)
    orch.asset_universe = ["EURUSD", "XAUUSD", "US500", "GBPUSD"]
    orch.settings = {
        "trading": {
            "scanner": {
                "enabled": True,
                "universe_mode": "watchlist_only",
                "triage_enabled": True,
            }
        }
    }
    seen_roles: list[str] = []
    seen_universe: list[str] = []

    async def _fake_scan(_store, *, tx, universe, profile, max_spread_atr_ratio):
        seen_universe.extend(universe)
        return {"candidates": [{"symbol": s} for s in universe], "rejected": []}

    class _FakeFacade:
        @staticmethod
        def resolve_llm_client(role: str, _settings):
            seen_roles.append(role)
            return SimpleNamespace()

    monkeypatch.setattr(
        "monika.application.analysis.scanner.multitf_opportunity_scanner.load_and_scan_from_store",
        _fake_scan,
    )
    monkeypatch.setattr(
        "monika.application.analysis.scanner.decision_opportunity_triage.triage_scanner_candidates",
        AsyncMock(side_effect=lambda cands, **_kw: {"promoted": cands}),
    )
    monkeypatch.setattr(
        "monika.core.container.resolve_port",
        lambda _name, _proto=None: object(),
    )
    monkeypatch.setattr("monika.core.container.invoke_runtime_hook", lambda _name: _FakeFacade)

    promoted = await orch._resolve_scanner_targets(
        object(),
        manual_override_symbols=["US500"],
        blackout_symbols=["US500", "GBPUSD"],
        quant_occupied_symbols=["XAUUSD"],
    )
    assert seen_roles == ["stage2_prescreen"]
    assert "EURUSD" in seen_universe and "US500" in seen_universe
    assert "GBPUSD" not in seen_universe and "XAUUSD" not in seen_universe
    assert set(promoted) == {"EURUSD", "US500"}
    assert orch._last_scanner_summary["guards"]["blocked"] == {
        "XAUUSD": "quant_occupied",
        "GBPUSD": "calendar_blackout",
    }

    # per_asset_node wires scanner + quant_occupied symbols cleanly
    captured_kwargs: dict[str, object] = {}

    async def _fake_run_all(
        session_factory,
        symbols=None,
        extra_context=None,
        per_symbol_contexts=None,
        bypass_prescreen=False,
        skip_cooldown=False,
        user_market_intel=None,
        enable_scanner=False,
        manual_override_symbols=None,
        blackout_symbols=None,
        quant_occupied_symbols=None,
    ):
        captured_kwargs.update(
            {
                "symbols": symbols,
                "enable_scanner": enable_scanner,
                "manual_override_symbols": manual_override_symbols,
                "blackout_symbols": blackout_symbols,
                "quant_occupied_symbols": quant_occupied_symbols,
            }
        )
        return {}

    fake_store = SimpleNamespace(
        open_tx=_fake_open_tx(),
        list_open_positions=AsyncMock(
            return_value=[SimpleNamespace(symbol="XAUUSD", source_strategy_id="london_gold_breakout")]
        ),
        count_open_positions=AsyncMock(return_value=1),
    )
    monkeypatch.setattr("monika.application.graph.nodes.per_asset_node._graph_store", lambda: fake_store)
    sched = SimpleNamespace(
        asset_universe=["EURUSD", "XAUUSD"],
        settings={
            "trading": {
                "auto_execute": False,
                "scanner": {"enabled": True, "manual_override": ["EURUSD"]},
            }
        },
        _per_asset=SimpleNamespace(run_all=_fake_run_all),
    )
    await per_asset_analysis_node(
        {"summary": {}, "stale_assets": [], "blackout_symbols": ["NZDUSD"]},
        {"configurable": {"scheduler": sched}},
    )
    assert captured_kwargs["enable_scanner"] is True
    assert captured_kwargs["quant_occupied_symbols"] == ["XAUUSD"]
    assert captured_kwargs["manual_override_symbols"] == ["EURUSD"]
    assert captured_kwargs["blackout_symbols"] == ["NZDUSD"]


@pytest.mark.asyncio
async def test_stage2bundle_pretriage_and_specialist_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    snap = Stage2Bundle.from_raw_tools(
        "XAUUSD",
        {"get_technical_indicators:H4": {"adx": 11.0, "regime": "RANGING"}, "get_order_flow": {"vpin": 0.9}},
    ).to_pretriage_snapshot()
    pipe = SpecialistPipeline(settings={"trading": {"specialist_decision_pretriage_enabled": True}})
    seen_state: dict[str, object] = {}

    async def _fake_classify(**kwargs):
        seen_state.update(kwargs["state"])
        return {
            "clearly_untradeable_wait": True,
            "_noul_probs": {"clearly_untradeable_wait": 0.95},
            "setup_potential": 0.0,
            "_score_spread_confidences": {"setup_potential": 0.90},
        }

    monkeypatch.setattr(
        "monika.application.analysis.stages.per_asset.specialist_pipeline.resolve_native_decision_client",
        lambda **_k: SimpleNamespace(classify_json=_fake_classify),
    )
    res = await pipe._pretriage_untradeable_wait("XAUUSD", {"pretriage_snapshot": snap})
    assert res is not None and seen_state["telemetry_snapshot"]["adx"] == 11.0
    assert seen_state["telemetry_snapshot"]["vpin"] == 0.9

    cons = compute_specialist_consensus_summary({"technical": "bullish", "macro": "bullish", "sentiment": "neutral"})
    assert cons["synergy_state"] == "uncrowded_institutional_synergy"


@pytest.mark.asyncio
async def test_post_nodes_reflection_refinement_and_output_verifier(monkeypatch: pytest.MonkeyPatch) -> None:
    # Reflection resolves JPY crosses, metals, SOLUSD, and ignores NaN confidence safely
    fake_store = SimpleNamespace(
        open_tx=_fake_open_tx(),
        get_latest_fundamental_brief=AsyncMock(
            return_value=SimpleNamespace(
                structured_json=json.dumps({"currency_bias": {"USD": "bullish", "JPY": "bearish"}})
            )
        ),
        get_latest_vix_close=AsyncMock(return_value=15.0),
    )
    monkeypatch.setattr("monika.application.graph.nodes.reflection_node._graph_store", lambda: fake_store)
    ref_out = await reflection_node(
        {
            "summary": {},
            "actionable_trades": [
                ("AUDJPY", {"decision": "buy", "confidence": float("nan"), "confluence_score": 7}),
                ("SOLUSD", {"decision": "sell", "confidence": 0.8, "confluence_score": 8}),
                ("XAGUSD", {"decision": "sell", "confidence": 0.75, "confluence_score": 7}),
            ],
            "asset_analyses": {},
        }
    )
    assert len(ref_out["actionable_trades"]) == 3

    # PlanRefinementNode fails closed on non-finite fields
    monkeypatch.setattr("monika.application.graph.nodes.plan_refinement_node._graph_store", lambda: fake_store)
    pr_out = await plan_refinement_node(
        {
            "refinement_count": 0,
            "rejection_feedback": {
                "rejected_items": [
                    {
                        "symbol": "EURUSD",
                        "reasons": ["lot heat"],
                        "trade": {"entry_price": float("nan"), "stop_loss": 1.0, "take_profit": 1.2, "decision": "buy"},
                    }
                ]
            },
            "summary": {},
        },
        {"configurable": {"scheduler": SimpleNamespace(settings={})}},
    )
    assert pr_out["actionable_trades"] == []

    # OutputVerifier rejects non-dict & non-finite numbers fail-closed
    ov = OutputVerifier()
    bad_out, _ = await ov.verify_and_correct(None, {}, "EURUSD", "bad", {}, SimpleNamespace(), max_retries=0)
    assert bad_out["decision"] == "wait" and bad_out["is_verified"] is False
    nan_fails = await ov._run_all_checks(
        None,
        {},
        "EURUSD",
        {
            "decision": "buy",
            "entry_price": 1.1,
            "stop_loss": 1.0,
            "take_profit": 1.3,
            "confluence_score": float("nan"),
            "priced_in_score": True,
        },
        {},
    )
    assert "confluence_score must be finite" in nan_fails
    assert "priced_in_score REQUIRED for buy/sell" in nan_fails
