"""Full branch and statement coverage tests for stages/per_asset non-mixin modules."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
import importlib
import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pandas as pd
import pytest

import monika.application.analysis.calculators.liquidity_sweep_detector as lsd_mod
import monika.application.analysis.calculators.technical_regime_calculator as trc_mod
import monika.application.analysis.calculators.unified_threshold_calculator as utc_mod
import monika.application.analysis.memory.chronicle_writer as cw_mod
import monika.application.analysis.memory.layered_memory as lm_mod
import monika.application.analysis.prefetch.stage2_prefetcher as s2p_mod
import monika.application.analysis.prompt.prompt_compiler as pc_mod
import monika.application.analysis.scenario_tree as sc_tree_mod
import monika.application.analysis.stages.per_asset.context_blocks as cblk_mod
import monika.application.analysis.stages.per_asset.context_builder as cbuild_mod
import monika.application.analysis.stages.per_asset.context_data_fetch as cdf_mod
import monika.application.analysis.stages.per_asset.context_helpers as ch_mod
import monika.application.analysis.stages.per_asset.runner as runner_mod
import monika.application.analysis.stages.per_asset.specialist_council as sc_mod
import monika.application.analysis.stages.per_asset.specialist_helpers as sh_mod
import monika.application.analysis.stages.per_asset.specialist_pipeline as sp_mod
import monika.application.analysis.stages.per_asset.specialist_synthesis as ss_mod
import monika.application.analysis.stages.per_asset.verifiers as ver_mod
import monika.application.analysis.strategies.registry as reg_mod
import monika.application.analysis.subagent_blackboard as bb_mod
import monika.application.analysis.validators.market_snapshot as ms_mod
import monika.application.analytics.analysis_tracker as at_mod
import monika.application.analytics.paper_tracker as pt_mod
import monika.application.analytics.specialist_tracker as st_trk_mod
import monika.application.protocol.enhanced_cds as ecds_mod
import monika.application.services.vector_factor_service as vfs_mod
import monika.application.skills.loader as sk_load_mod
import monika.application.validation.data_validator as dv_mod
import monika.core.config.role_profiles as rp_mod
import monika.core.primitives.clock as clock
import monika.domain.market.market_data_bus as mdb_mod
import monika.domain.ports.analysis_repository as ana_repo_mod
import monika.domain.ports.macro_data_port as macro_port_mod
import monika.domain.ports.memory_store_port as mem_port_mod
from monika.application.analysis.stages.per_asset.context_builder import ContextBuilder
from monika.application.analysis.stages.per_asset.evaluation_context import (
    AssetEvaluationContext,
    get_active_evaluation_context,
    reset_active_evaluation_context,
    set_active_evaluation_context,
)
from monika.application.analysis.stages.per_asset.pipeline import PerAssetPipeline
from monika.application.analysis.stages.per_asset.runner import PerAssetRunner
from monika.application.analysis.stages.per_asset.specialist_council import (
    SpecialistCouncil,
    SpecialistRole,
    SpecialistVote,
    TradeAction,
    compute_specialist_consensus_summary,
    format_specialist_consensus_summary,
)
from monika.application.analysis.stages.per_asset.specialist_pipeline import SpecialistPipeline
from monika.application.analysis.stages.per_asset.verifiers import VerifierService


def _restore_ports() -> None:
    from monika.application.bootstrap import ensure_infra_ports_registered

    ensure_infra_ports_registered()


@asynccontextmanager
async def _scope_for(session: Any):
    yield session


@pytest.mark.asyncio
async def test_pipeline_evaluation_context_runner_and_context_helpers(
    monkeypatch: pytest.MonkeyPatch, db_session: Any
) -> None:
    # 1. evaluation_context
    assert get_active_evaluation_context() is None
    ctx = AssetEvaluationContext(symbol="EURUSD", session=db_session)
    tok = set_active_evaluation_context(ctx)
    try:
        assert get_active_evaluation_context() is ctx
        assert get_active_evaluation_context("EURUSD") is ctx
        assert get_active_evaluation_context("GBPUSD") is None
    finally:
        reset_active_evaluation_context(tok)

    # 2. pipeline
    fake_runner = SimpleNamespace(
        settings={"trading": {"risk": {}}},
        run_one=AsyncMock(return_value={"ok": 1}),
        run_all=AsyncMock(return_value={"ok": 2}),
    )
    pipe = PerAssetPipeline(fake_runner)
    built_ctx = pipe.create_context(db_session, "XAUUSD")
    assert built_ctx.symbol == "XAUUSD"
    assert await pipe.run_one(db_session, "XAUUSD") == {"ok": 1}
    assert await pipe.run_all(db_session) == {"ok": 2}

    # 3. runner helpers & init fallbacks
    assert runner_mod._get_asyncio() is asyncio
    assert runner_mod._get_clock() is clock
    with monkeypatch.context() as mp:

        def _selective_client(role: str, _cfg: Any = None) -> Any:
            if role in ("stage2_per_asset_secondary", "stage2_prescreen"):
                raise RuntimeError("unconfigured")
            return SimpleNamespace(model="p")

        mp.setattr(runner_mod, "get_client_for_task", _selective_client)
        r = PerAssetRunner({"llm": {"task_roles": {"stage2_prescreen": {"primary": "fast-tier"}}}})
        assert r.secondary_client is r.primary_client and r._prescreen_client is None

    # 4. context_helpers
    assert ch_mod._get_clock() is clock
    assert "EURUSD" in ch_mod._format_stage2_synergy_and_execution_rules("EURUSD")
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "monika.application.skills.loader", None)
        reloaded = importlib.reload(ch_mod)
        assert reloaded._compose_skill is None and reloaded.get_dynamic_micro_skills is None
    importlib.reload(ch_mod)


@pytest.mark.asyncio
async def test_context_data_fetch_blocks_and_builder_full(monkeypatch: pytest.MonkeyPatch, db_session: Any) -> None:
    now = datetime(2026, 9, 6, 15, 0, tzinfo=timezone.utc)  # Sunday weekend day (weekday == 6)
    clock.set_simulated_now(now)
    orig_loader_compose = sk_load_mod.compose_system_prompt
    try:
        cb = ContextBuilder(
            {"trading": {"risk": {"min_rr_ratio": 1.5}, "on_skill_load_failure": "abort"}, "analysis": {}}
        )
        cb.always_open_assets = ("BTCUSD",)
        assert cdf_mod._get_clock() is clock
        assert cblk_mod._get_clock() is clock
        assert cbuild_mod._get_clock() is clock

        # _fetch_dynamic_micro_lessons
        mem_port_mod.register_memory_store_port_factory(lambda _s: None)
        assert await cb._fetch_dynamic_micro_lessons(db_session, "EURUSD") == ""

        class _CFMemPort:
            def __init__(self, lessons: list[dict[str, Any]]) -> None:
                self._lessons = lessons

            async def get_candidate_lessons(self, **_kw: Any) -> list[dict[str, Any]]:
                return self._lessons

        mem_port_mod.register_memory_store_port_factory(
            lambda _s: _CFMemPort(
                [
                    {"symbol": "EURUSD", "lesson_text": "Wait sweep", "win_rate_delta": 0.12, "promoted_at": now},
                    {"symbol": None, "lesson_text": "Keep SL wide", "win_rate_delta": 0.0},
                    {"symbol": "GBPUSD", "lesson_text": "Other"},
                ]
            )
        )
        dl_txt = await cb._fetch_dynamic_micro_lessons(db_session, "EURUSD")
        assert "Wait sweep" in dl_txt and "[WR delta:" in dl_txt and "Keep SL wide" in dl_txt

        # _fetch_previous_analysis
        ana_repo_mod.register_analysis_data_port_factory(lambda _s: None)
        assert await cb._fetch_previous_analysis(db_session, "EURUSD") == ""

        class _CFDataPort:
            def __init__(self, mode: str = "rich") -> None:
                self._mode = mode
                self._cfg_calls = 0

            async def get_recent_analyses(self, **_kw: Any) -> list[dict[str, Any]]:
                if self._mode == "empty":
                    return []
                return [
                    {
                        "id": 1,
                        "generated_at": now.replace(tzinfo=None) - timedelta(hours=2),
                        "decision": "buy",
                        "confidence": 0.8,
                        "stop_loss": 1.0,
                        "take_profit": 1.2,
                        "direction_correct_4h": True,
                        "decision_source": "llm_stage2",
                    },
                    {
                        "id": 2,
                        "generated_at": now - timedelta(hours=4),
                        "decision": "sell",
                        "confidence": 0.7,
                        "direction_correct_4h": False,
                        "decision_source": None,
                    },
                    {
                        "id": None,
                        "generated_at": now - timedelta(hours=6),
                        "decision": "wait",
                        "confidence": 0.5,
                        "direction_correct_4h": None,
                        "decision_source": "other",
                    },
                ]

            async def get_paper_trade_by_analysis_id(self, aid: int) -> Any:
                if aid == 1:
                    return {
                        "status": "closed",
                        "exit_reason": "sl_hit" if self._mode == "all_sl" else "tp_hit",
                        "pnl_pct": 1.0,
                        "holding_hours": 2.0,
                    }
                if aid == 2:
                    return (
                        {"status": "closed", "exit_reason": "sl_hit", "pnl_pct": -1.0, "holding_hours": 1.0}
                        if self._mode == "all_sl"
                        else {"status": "open", "entry_price": 1.1}
                    )
                return None

            async def get_system_config(self, key: str) -> Any:
                self._cfg_calls += 1
                if self._mode == "bad_pre":
                    return "{bad"
                if self._mode == "empty_pre":
                    return None
                if self._mode == "empty_dict_pre":
                    return json.dumps({"computed_at": "t1"})
                if key == "score_inflation_correction_threshold":
                    return json.dumps(
                        {
                            "set_at": (now - timedelta(days=1)).replace(tzinfo=None).isoformat(),
                            "expires_days": 7,
                            "threshold": 8,
                        }
                    )
                if key == "llm_preprocessed_latest":
                    return None
                return json.dumps(
                    {
                        "computed_at": "2026-09-06",
                        "cot_narrative": "Specs long",
                        "cot_signals": {"EUR": {"net": 100}, "GBPUSD": {"net": 50}, "XAUUSD": {"net": 1}},
                        "indicator_signals": {"EURUSD": {"rsi": 55}},
                        "surprise_summary": {"EUR": {"delta": 0.2}},
                    }
                )

            async def get_paper_trades(self, **_kw: Any) -> list[dict[str, Any]]:
                if self._mode == "streak":
                    return [{"pnl_pct": -0.5, "exit_reason": "sl_hit"} for _ in range(3)]
                if self._mode == "broken_streak":
                    return [
                        {"pnl_pct": 1.0, "exit_reason": "tp_hit"},
                        {"pnl_pct": -0.5, "exit_reason": "sl_hit"},
                        {"pnl_pct": -0.5, "exit_reason": "sl_hit"},
                    ]
                return []

            async def get_ohlcv_bars(self, sym: str, tf: str, limit: int = 20) -> list[dict[str, Any]]:
                if self._mode == "empty":
                    return []
                if tf == "D1" and self._mode == "fallback_h4":
                    return [{"high": 1.1, "low": 1.0, "close": 1.05}]
                if tf == "H4" and self._mode == "short_disp":
                    return [{"high": 1.2, "low": 1.0, "close": 1.1}, {"high": 1.2, "low": 1.0, "close": 1.11}]
                if tf == "H1":
                    return [
                        {"timestamp": i, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "volume": 10}
                        for i in range(limit)
                    ]
                base_c = 1.02 if self._mode == "discount" else (1.19 if self._mode == "premium" else 1.10)
                return [{"timestamp": i, "high": 1.20, "low": 1.00, "close": base_c} for i in range(limit)]

            async def get_active_smc_zones(self, _sym: str, _tfs: list[str], limit: int = 10) -> dict[str, Any]:
                if self._mode == "empty":
                    return {}
                return {
                    "order_blocks": [
                        {"direction": "bullish", "price_low": 1.00, "price_high": 1.01},
                        {"direction": "bearish", "price_low": 1.19, "price_high": 1.21},
                    ]
                }

        ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("all_sl"))
        prev_all_sl = await cb._fetch_previous_analysis(db_session, "EURUSD")
        assert "SYSTEMATIC ALERT" in prev_all_sl and "[GAGAL]" in prev_all_sl

        class _CFDataBuy(_CFDataPort):
            async def get_recent_analyses(self, **_kw: Any) -> list[dict[str, Any]]:
                return [
                    {"id": 9, "generated_at": now, "decision": "buy", "confidence": 0.8},
                    {"id": 10, "generated_at": now, "decision": "sell", "confidence": 0.7},
                ]

            async def get_paper_trade_by_analysis_id(self, aid: int) -> Any:
                if aid == 9:
                    return {"status": "closed", "exit_reason": "tp_hit", "pnl_pct": 1.0, "holding_hours": 1.0}
                return {"status": "cancelled", "entry_price": 1.09}

        ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataBuy("rich"))
        await cb._fetch_previous_analysis(db_session, "EURUSD")

        class _CFDataBuyUnexec(_CFDataPort):
            async def get_recent_analyses(self, **_kw: Any) -> list[dict[str, Any]]:
                return [
                    {"id": 9, "generated_at": now, "decision": "buy", "confidence": 0.8},
                    {"id": 10, "generated_at": now, "decision": "wait", "confidence": 0.7},
                    {"id": 98, "generated_at": now, "decision": "buy", "confidence": 0.75},
                ]

            async def get_paper_trade_by_analysis_id(self, aid: int) -> Any:
                if aid == 9:
                    return {"status": "open", "entry_price": 1.08}
                return None

        ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataBuyUnexec("rich"))
        unexec_txt = await cb._fetch_previous_analysis(db_session, "EURUSD")
        assert "Trade still open" in unexec_txt and "Not executed" in unexec_txt

        class _CFMixedClosed(_CFDataPort):
            async def get_recent_analyses(self, **_kw: Any) -> list[dict[str, Any]]:
                return [
                    {
                        "id": 11,
                        "generated_at": now,
                        "decision": "buy",
                        "confidence": 0.8,
                        "decision_source": "llm_stage2",
                    },
                    {
                        "id": 12,
                        "generated_at": now,
                        "decision": "sell",
                        "confidence": 0.7,
                        "decision_source": "llm_stage2",
                    },
                ]

            async def get_paper_trade_by_analysis_id(self, aid: int) -> Any:
                return {
                    "status": "closed",
                    "exit_reason": "tp_hit" if aid == 11 else "sl_hit",
                    "pnl_pct": 1.0,
                    "holding_hours": 1.0,
                }

        ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFMixedClosed("rich"))
        assert "SYSTEMATIC ALERT" not in await cb._fetch_previous_analysis(db_session, "EURUSD")

        # _compute_final_threshold_note & _fetch_precomputed_data & _get_performance_context
        with monkeypatch.context() as mp:
            mp.setattr(utc_mod, "compute_unified_confluence_threshold", AsyncMock(return_value=(7, "reason")))
            mp.setattr(
                at_mod,
                "get_per_asset_bias_report",
                AsyncMock(
                    return_value={
                        "flagged_combinations": {
                            "OTHER_buy": {"recommendation": "cut", "win_rate": 20, "trades": 5},
                            "EURUSD_buy": {"recommendation": "cut", "win_rate": 20, "trades": 5},
                        }
                    }
                ),
            )
            assert "SYSTEMATIC BIAS DETECTED" in await cb._compute_final_threshold_note(db_session, "EURUSD", 0.8)
            mp.setattr(at_mod, "get_per_asset_bias_report", AsyncMock(side_effect=RuntimeError("bias err")))
            assert "MANDATORY THRESHOLD" in await cb._compute_final_threshold_note(db_session, "EURUSD", 0.8)

            ana_repo_mod.register_analysis_data_port_factory(lambda _s: None)
            assert await cb._fetch_precomputed_data(db_session, "EURUSD") == ""
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("empty_pre"))
            assert await cb._fetch_precomputed_data(db_session, "EURUSD") == ""
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("bad_pre"))
            assert await cb._fetch_precomputed_data(db_session, "EURUSD") == ""
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("empty_dict_pre"))
            assert await cb._fetch_precomputed_data(db_session, "EURUSD") == ""

            class _CFCotCodePort(_CFDataPort):
                async def get_system_config(self, key: str) -> Any:
                    if key == "llm_preprocessed_latest":
                        return json.dumps(
                            {
                                "computed_at": "2026-09-06",
                                "cot_narrative": "Specs long",
                                "cot_signals": {cdf_mod.get_cot_code_for_symbol("EURUSD") or "EURO FX": {"net": 100}},
                                "indicator_signals": {"EURUSD": {"rsi": 55}},
                                "surprise_summary": {"EUR": {"delta": 0.2}},
                            }
                        )
                    return None

            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFCotCodePort("rich"))
            assert "Institutional Positioning Narrative" in await cb._fetch_precomputed_data(db_session, "EURUSD")
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("rich"))
            assert "COT Signal (GBPUSD)" in await cb._fetch_precomputed_data(db_session, "GBPUSD")

            # _get_performance_context branches (<35%, 35-45%, >=45%, streak, broken_streak, trades<3, bad tracker.settings, flagged, err)
            class _FakePT:
                settings = {"trading": {"paper_trading": {"streak_risk_scale_factor": 0.4}}}

                def __init__(self, wr: float, trades: int = 6) -> None:
                    self._wr = wr
                    self._tr = trades

                async def get_statistics(self, _s: Any) -> dict[str, Any]:
                    return {"by_symbol": {"EURUSD": {"trades": self._tr, "win_rate": self._wr, "pnl_pct": -2.0}}}

            class _BadSettingsPT:
                @property
                def settings(self) -> Any:
                    raise RuntimeError("settings err")

                async def get_statistics(self, _s: Any) -> dict[str, Any]:
                    return {"by_symbol": {"EURUSD": {"trades": 6, "win_rate": 30.0, "pnl_pct": -2.0}}}

            mp.setattr(pt_mod, "PaperTracker", _BadSettingsPT)
            mp.setattr(
                at_mod,
                "get_per_asset_bias_report",
                AsyncMock(
                    return_value={
                        "flagged_combinations": {
                            "EURUSD_buy": {"win_rate": 25.0, "trades": 6},
                            "GBPUSD_sell": {"win_rate": 20.0, "trades": 5},
                        }
                    }
                ),
            )
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("streak"))
            perf1 = await cb._get_performance_context(db_session, "EURUSD")
            assert "CONSECUTIVE LOSS ALERT" in perf1 and "50%" in perf1

            mp.setattr(pt_mod, "PaperTracker", lambda: _FakePT(30.0, 6))
            assert "60%" in await cb._get_performance_context(db_session, "EURUSD")

            mp.setattr(pt_mod, "PaperTracker", lambda: _FakePT(40.0, 6))
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("broken_streak"))
            assert "WASPADA" in await cb._get_performance_context(db_session, "EURUSD")

            mp.setattr(pt_mod, "PaperTracker", lambda: _FakePT(60.0, 6))
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("rich"))
            assert "Paper trades" in await cb._get_performance_context(db_session, "EURUSD")

            mp.setattr(pt_mod, "PaperTracker", lambda: _FakePT(60.0, 2))
            mp.setattr(at_mod, "get_per_asset_bias_report", AsyncMock(return_value={"flagged_combinations": {}}))
            assert await cb._get_performance_context(db_session, "EURUSD") == ""
            assert await cb._get_performance_context(db_session, "XAUUSD") == ""

            mp.setattr(pt_mod, "PaperTracker", lambda: (_ for _ in ()).throw(RuntimeError("pt fail")))
            assert await cb._get_performance_context(db_session, "EURUSD") == ""

        # _build_user_message & _build_trimmed_user_message
        for sym in ("XTIUSD", "BTCUSD", "XAUUSD", "EURUSD"):
            assert sym in cb._build_user_message(sym)
        assert "get_eia_oil_inventory" in cb._build_trimmed_user_message("XTIUSD")
        assert "get_eia_oil_inventory" not in cb._build_trimmed_user_message("EURUSD")

        # _build_stage2_context_blocks full coverage across spatial / VIX / weekend / memory / snapshot / edge / vector / coherence
        with monkeypatch.context() as mp:
            mp.setattr(cb, "_fetch_stage1_confidence", AsyncMock(return_value=0.8), raising=False)
            mp.setattr(cb, "_compute_final_threshold_note", AsyncMock(return_value="TH_NOTE"))
            mp.setattr(at_mod, "compute_dynamic_factor_weights", AsyncMock(return_value="DYN_W"))
            mp.setattr(cb, "_get_performance_context", AsyncMock(return_value="PERF_CTX"))
            mp.setattr(cb, "_fetch_previous_analysis", AsyncMock(return_value="PREV_CTX"))
            mp.setattr(lm_mod.LayeredMemoryManager, "_detect_regime", AsyncMock(return_value="TREND"))
            mp.setattr(
                lm_mod.LayeredMemoryManager, "get_core_memory", AsyncMock(return_value="line one over 15 chars\nshort")
            )
            mp.setattr(
                lm_mod.LayeredMemoryManager,
                "get_symbol_memory",
                AsyncMock(return_value="line one over 15 chars\nsym line over 15 chars"),
            )
            mp.setattr(cb, "_fetch_dynamic_micro_lessons", AsyncMock(return_value="dyn line over 15 chars"))
            mp.setattr(ms_mod.VerifiedMarketSnapshot, "compute", AsyncMock(return_value={"latest_close": 1.1}))
            mp.setattr(trc_mod, "classify_market_regime", AsyncMock(return_value={"regime": "TRENDING"}))
            sig_ok = SimpleNamespace(
                valid=True,
                direction="buy",
                strategy_id="S1",
                confidence=0.8,
                stop_loss=1.0,
                take_profit=1.2,
                rationale="edge",
            )
            mp.setattr(reg_mod.StrategyRegistry, "evaluate_all", AsyncMock(return_value=[sig_ok]))
            mp.setattr(mdb_mod.MarketDataBus, "get_instance", lambda: (_ for _ in ()).throw(RuntimeError("bus err")))
            mp.setattr(
                vfs_mod.VectorFactorService,
                "evaluate_async",
                AsyncMock(return_value=SimpleNamespace(factor_count=2, to_prompt_context=lambda: "VF_CTX")),
            )
            mp.setattr(
                lsd_mod,
                "detect_liquidity_sweep",
                AsyncMock(return_value={"sweep_detected": True, "sweep_direction": "buy_side"}),
            )

            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("discount"))
            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_news_items_window=AsyncMock(return_value=[{"title": "N"}]),
                    get_latest_vix=AsyncMock(return_value={"close": 35.0}),
                )
            )
            brief_ok = SimpleNamespace(
                generated_at=(now - timedelta(hours=3)).replace(tzinfo=None),
                structured_json=json.dumps(
                    {
                        "per_asset_macro_matrix": {"EURUSD": {"directional_bias": "bullish", "confidence": 0.8}},
                        "asset_priced_in_scores": {"EURUSD": 4},
                    }
                ),
            )
            blocks1 = await cb._build_stage2_context_blocks(
                db_session, "EURUSD", brief_ok, now, "EXTRA", None, "COH_MSG"
            )
            titles1 = [t for t, _ in blocks1]
            assert (
                "ADAPTIVE THRESHOLD" in titles1
                and "STALENESS WARNING" in titles1
                and "VIX CONTEXT" in titles1
                and "QUANT ALPHA SIGNALS (EDGE STRATEGIES)" in titles1
                and "SSVP CONTEXT DIVERGENCE" in titles1
            )

            # Second pass: read_session_scope inflation + weights err + fallback H4 + 2-bar disp + sell_side sweep + VIX caution + weekend BTCUSD + duplicate coherence skipped
            mp.setattr(cblk_mod, "get_read_session_scope", lambda: _scope_for(db_session))
            mp.setattr(at_mod, "compute_dynamic_factor_weights", AsyncMock(side_effect=RuntimeError("w err")))
            mp.setattr(
                lsd_mod,
                "detect_liquidity_sweep",
                AsyncMock(return_value={"sweep_detected": True, "sweep_direction": "sell_side"}),
            )
            mp.setattr(trc_mod, "classify_market_regime", AsyncMock(side_effect=RuntimeError("reg err")))
            mp.setattr(reg_mod.StrategyRegistry, "evaluate_all", AsyncMock(side_effect=RuntimeError("st err")))
            mp.setattr(ms_mod.VerifiedMarketSnapshot, "compute", AsyncMock(return_value={}))
            mp.setattr(lm_mod.LayeredMemoryManager, "get_core_memory", AsyncMock(side_effect=RuntimeError("mem err")))
            mp.setattr(
                mdb_mod.MarketDataBus,
                "get_instance",
                lambda: SimpleNamespace(
                    get_candles_df=lambda *_a, **_kw: pd.DataFrame(
                        [{"open": 1, "high": 2, "low": 1, "close": 1.5, "volume": 1}] * 16
                    )
                ),
            )
            mp.setattr(
                vfs_mod.VectorFactorService,
                "evaluate_async",
                AsyncMock(return_value=SimpleNamespace(factor_count=0, to_prompt_context=lambda: "")),
            )

            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("short_disp"))
            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_news_items_window=AsyncMock(return_value=[]),
                    get_latest_vix=AsyncMock(return_value={"close": 27.0}),
                )
            )
            brief_bad_j = SimpleNamespace(generated_at=now - timedelta(hours=3), structured_json="{bad")
            blocks2 = await cb._build_stage2_context_blocks(
                None, "BTCUSD", brief_bad_j, now, "[SSVP WARNING — BTCUSD] dup", 0.7, "SSVP"
            )
            titles2 = [t for t, _ in blocks2]
            assert "WEEKEND MODE" in titles2 and "SSVP CONTEXT DIVERGENCE" not in titles2

            # Third pass: empty all optional blocks cleanly
            mp.setattr(cb, "_compute_final_threshold_note", AsyncMock(return_value=""))
            mp.setattr(at_mod, "compute_dynamic_factor_weights", AsyncMock(return_value=""))
            mp.setattr(cb, "_get_performance_context", AsyncMock(return_value=""))
            mp.setattr(cb, "_fetch_previous_analysis", AsyncMock(return_value=""))
            mp.setattr(lm_mod.LayeredMemoryManager, "get_core_memory", AsyncMock(return_value=""))
            mp.setattr(lm_mod.LayeredMemoryManager, "get_symbol_memory", AsyncMock(return_value=""))
            mp.setattr(cb, "_fetch_dynamic_micro_lessons", AsyncMock(return_value=""))
            mp.setattr(ms_mod.VerifiedMarketSnapshot, "compute", AsyncMock(side_effect=RuntimeError("snap err")))
            mp.setattr(
                reg_mod.StrategyRegistry,
                "evaluate_all",
                AsyncMock(return_value=[SimpleNamespace(valid=False, direction="buy")]),
            )
            mp.setattr(
                mdb_mod.MarketDataBus,
                "get_instance",
                lambda: SimpleNamespace(get_candles_df=lambda *_a, **_kw: pd.DataFrame([{"open": 1}])),
            )
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _CFDataPort("empty"))
            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(get_latest_vix=AsyncMock(return_value=None))
            )
            blocks3 = await cb._build_stage2_context_blocks(db_session, "EURUSD", None, now, "", 0.8, "")
            assert isinstance(blocks3, list)

            # Fourth pass: D1<5 & empty H4, expired inflation & aware set_at & bad json, age<=2h, no sym_ctx/sym_pi,
            # breakout (+/-) & chop & premium telemetry, dedup whitespace, vector err, VIX err
            class _CFDataBlocksEdge(_CFDataPort):
                def __init__(self, mode: str) -> None:
                    super().__init__(mode)

                async def get_system_config(self, key: str) -> Any:
                    if key == "score_inflation_correction_threshold":
                        return (
                            "{bad"
                            if self._mode == "bad_infl"
                            else json.dumps({"set_at": (now - timedelta(days=10)).isoformat(), "expires_days": 7})
                        )
                    return None

                async def get_ohlcv_bars(self, sym: str, tf: str, limit: int = 20) -> list[dict[str, Any]]:
                    if self._mode == "d1_small_no_h4":
                        return [{"high": 1.1, "low": 1.0, "close": 1.05}] if tf == "D1" else []
                    if tf == "H4" and self._mode == "no_disp":
                        return []
                    if tf == "H4" and self._mode in ("bull_break", "eq_break_miss"):
                        return [
                            {"high": 1.02, "low": 1.00, "close": 1.20},
                            {"high": 1.02, "low": 1.00, "close": 1.05},
                            {"high": 1.02, "low": 1.00, "close": 1.05},
                            {"high": 1.02, "low": 1.00, "close": 1.00},
                        ]
                    if tf == "H4" and self._mode == "bear_break":
                        return [
                            {"high": 1.02, "low": 1.00, "close": 1.00},
                            {"high": 1.02, "low": 1.00, "close": 1.05},
                            {"high": 1.02, "low": 1.00, "close": 1.05},
                            {"high": 1.02, "low": 1.00, "close": 1.20},
                        ]
                    if tf == "H4" and self._mode == "chop":
                        return [{"high": 1.05, "low": 1.00, "close": 1.10}] * 5
                    if tf == "H4" and self._mode == "prem_mild":
                        return [{"high": 1.05, "low": 1.00, "close": 1.10}] * 5
                    return [
                        {
                            "timestamp": i,
                            "high": 1.20,
                            "low": 1.00,
                            "close": 1.19
                            if self._mode in ("bull_break", "prem_mild")
                            else (1.02 if self._mode == "bear_break" else 1.10),
                        }
                        for i in range(limit)
                    ]

            mp.setattr(lm_mod.LayeredMemoryManager, "get_core_memory", AsyncMock(return_value="   "))
            mp.setattr(
                lm_mod.LayeredMemoryManager,
                "get_symbol_memory",
                AsyncMock(return_value="duplicate long memory line over 15"),
            )
            mp.setattr(cb, "_fetch_dynamic_micro_lessons", AsyncMock(return_value="duplicate long memory line over 15"))
            mp.setattr(vfs_mod.VectorFactorService, "evaluate_async", AsyncMock(side_effect=RuntimeError("vf err")))
            mp.setattr(
                mdb_mod.MarketDataBus,
                "get_instance",
                lambda: SimpleNamespace(
                    get_candles_df=lambda *_a, **_kw: pd.DataFrame(
                        [{"open": 1, "high": 2, "low": 1, "close": 1.5, "volume": 1}] * 16
                    )
                ),
            )
            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(get_latest_vix=AsyncMock(side_effect=RuntimeError("vix err")))
            )
            for mode in (
                "d1_small_no_h4",
                "no_disp",
                "bull_break",
                "bear_break",
                "chop",
                "prem_mild",
                "eq_break_miss",
                "bad_infl",
            ):
                ana_repo_mod.register_analysis_data_port_factory(lambda _s, m=mode: _CFDataBlocksEdge(m))
                mp.setattr(
                    lsd_mod,
                    "detect_liquidity_sweep",
                    AsyncMock(side_effect=RuntimeError("sw err"))
                    if mode == "d1_small_no_h4"
                    else AsyncMock(return_value={"sweep_detected": False}),
                )
                b_edge = SimpleNamespace(
                    generated_at=now - timedelta(hours=1),
                    structured_json=json.dumps(
                        {
                            "per_asset_macro_matrix": {
                                "EURUSD": {"directional_bias": "bullish"} if mode == "no_disp" else {}
                            },
                            "asset_priced_in_scores": {},
                        }
                    ),
                )
                await cb._build_stage2_context_blocks(db_session, "EURUSD", b_edge, now, "", 0.8, "")

        # context_builder: _fetch_stage2_bundle & _compose_stage2_system_prompt
        with monkeypatch.context() as mp:
            mp.setattr(
                s2p_mod,
                "Stage2DataBundler",
                lambda *_a, **_kw: SimpleNamespace(fetch_bundle=AsyncMock(return_value=("X" * 600, {"a": 1}))),
            )
            _db1, _rb1, ok1, g1 = await cb._fetch_stage2_bundle(db_session, "EURUSD", "EUR")
            assert ok1 is True and "BASELINE DATA AVAILABLE" in g1

            mp.setattr(
                s2p_mod,
                "Stage2DataBundler",
                lambda *_a, **_kw: SimpleNamespace(fetch_bundle=AsyncMock(side_effect=RuntimeError("b err"))),
            )
            _, _, ok2, g2 = await cb._fetch_stage2_bundle(db_session, "EURUSD", "EUR")
            assert ok2 is False and "PHASE 0-3" in g2

            cb.settings = {"trading": {"caveman_mode": False, "on_skill_load_failure": "abort"}, "analysis": {}}
            mp.setattr(
                cbuild_mod,
                "_compose_skill",
                lambda *a, **_kw: "{SYMBOL} {symbol} {cot_code} {effective_threshold} {tool_order_guidance}",
            )
            mp.setattr(lm_mod.LayeredMemoryManager, "get_identity", lambda _self: "")
            mp.setattr(cbuild_mod, "get_dynamic_micro_skills", lambda *_a: [])
            mp.setattr(cbuild_mod, "get_cache_breakpoint_manager_cls", lambda: None)
            sys_no_cav, _ = cb._compose_stage2_system_prompt("EURUSD", "EUR", 7, "guide")
            assert isinstance(sys_no_cav, tuple)

            cb.settings = {"trading": {"caveman_mode": True, "on_skill_load_failure": "abort"}, "analysis": {}}
            mp.setattr(
                lm_mod.LayeredMemoryManager, "get_identity", lambda _self: (_ for _ in ()).throw(RuntimeError("id err"))
            )
            mp.setattr(
                cbuild_mod, "get_dynamic_micro_skills", lambda *_a: (_ for _ in ()).throw(RuntimeError("dms err"))
            )
            sys_errs, _ = cb._compose_stage2_system_prompt("EURUSD", "EUR", 7, "guide")
            assert isinstance(sys_errs, tuple)

            mp.setattr(lm_mod.LayeredMemoryManager, "get_identity", lambda _self: "SOUL")
            mp.setattr(cbuild_mod, "get_dynamic_micro_skills", None)
            mp.setattr(sk_load_mod, "get_dynamic_micro_skills", lambda *_a: ["extra_micro_skill"])
            mp.setattr(
                cbuild_mod, "get_cache_breakpoint_manager_cls", lambda: SimpleNamespace(CANONICAL_TIER0_ANCHOR="ANCHOR")
            )
            sys_ok, err_none = cb._compose_stage2_system_prompt(
                "EURUSD", "EUR", 7, "guide", detected_regime="TREND", active_playbook="pb1"
            )
            assert err_none is None and isinstance(sys_ok, tuple)

            # _compose_skill fail -> notifier bg task (first + second reuse of _bg_tasks) + None notifier + abort vs continue
            cb.settings["trading"]["on_skill_load_failure"] = "abort"
            mp.setattr(
                cbuild_mod, "_compose_skill", lambda *_a, **_kw: (_ for _ in ()).throw(FileNotFoundError("missing"))
            )
            mp.setattr(cbuild_mod, "get_notifier", lambda: SimpleNamespace(send_critical=AsyncMock()))
            sys_ab, abort_res = cb._compose_stage2_system_prompt("EURUSD", None, 7, "guide")
            assert sys_ab == "" and abort_res is not None and abort_res["decision"] == "wait"
            sys_ab2, abort_res2 = cb._compose_stage2_system_prompt("EURUSD", None, 7, "guide")
            assert sys_ab2 == "" and abort_res2 is not None
            mp.setattr(cbuild_mod, "get_notifier", lambda: None)
            sys_ab3, abort_res3 = cb._compose_stage2_system_prompt("EURUSD", None, 7, "guide")
            assert sys_ab3 == "" and abort_res3 is not None
            await asyncio.sleep(0)  # allow done callback cleanup

            cb.settings["trading"]["on_skill_load_failure"] = "continue"
            mp.setattr(cbuild_mod, "get_notifier", lambda: (_ for _ in ()).throw(RuntimeError("not err")))
            sys_cont, err_cont = cb._compose_stage2_system_prompt("EURUSD", None, 7, "guide")
            assert err_cont is None and isinstance(sys_cont, tuple)

            mp.setattr(cbuild_mod, "_compose_skill", None)
            sys_none, err_none2 = cb._compose_stage2_system_prompt("EURUSD", None, 7, "guide")
            assert err_none2 is None and isinstance(sys_none, tuple)
    finally:
        clock.reset_to_system_time()
        _restore_ports()
        sk_load_mod.compose_system_prompt = orig_loader_compose


@pytest.mark.asyncio
async def test_specialist_council_helpers_pipeline_synthesis_and_verifiers(
    monkeypatch: pytest.MonkeyPatch, db_session: Any
) -> None:
    now = datetime(2026, 9, 3, 14, 0, tzinfo=timezone.utc)  # Thursday active hour
    clock.set_simulated_now(now)
    orig_prompts = dict(sh_mod.SPECIALIST_PROMPTS)
    try:
        # 1. specialist_council: normalization, formatting, consensus, all 5 votes & evaluate
        v_bull = SpecialistVote(role=SpecialistRole.MACRO, bias="BULLISH", confidence=0.9, rationale="r")
        assert (
            compute_specialist_consensus_summary(
                {"technical": v_bull, "macro": {"directional_bias": "bullish"}, "sentiment": "neutral"}
            )["synergy_state"]
            == "uncrowded_institutional_synergy"
        )
        assert (
            compute_specialist_consensus_summary(
                {"technical": "bearish", "macro": "bearish", "sentiment": "bearish"}, dealing_range_pos=0.70
            )["synergy_state"]
            == "institutional_contrarian_synergy"
        )
        assert (
            compute_specialist_consensus_summary(
                {"technical": "bullish", "macro": "bullish", "sentiment": "bullish"}, dealing_range_pos=0.30
            )["synergy_state"]
            == "institutional_contrarian_synergy"
        )
        assert (
            compute_specialist_consensus_summary(
                {"technical": "bullish", "macro": "bullish", "sentiment": "bullish"}, retail_long_pct=75.0
            )["synergy_state"]
            == "crowded_unanimous_exhaustion"
        )
        assert (
            compute_specialist_consensus_summary(
                {"technical": "bearish", "macro": "bearish", "sentiment": "bearish"}, retail_long_pct=50.0
            )["synergy_state"]
            == "institutional_alignment"
        )
        assert (
            compute_specialist_consensus_summary({"technical": "bullish", "macro": "bullish", "sentiment": "bullish"})[
                "synergy_state"
            ]
            == "crowded_unanimous_exhaustion"
        )
        assert (
            compute_specialist_consensus_summary(
                {"technical": "bullish", "macro": "bullish", "sentiment": "bullish"}, dealing_range_pos=0.70
            )["synergy_state"]
            == "crowded_unanimous_exhaustion"
        )
        assert compute_specialist_consensus_summary(
            {"technical": "bullish", "macro": "bearish", "sentiment": "bullish"}, retail_long_pct=50.0
        )
        assert (
            compute_specialist_consensus_summary({"technical": "bullish", "macro": "bearish", "sentiment": "neutral"})[
                "synergy_state"
            ]
            == "technical_macro_conflict"
        )
        assert (
            compute_specialist_consensus_summary({"technical": "bearish", "macro": "bullish", "sentiment": "bullish"})[
                "dominant_bias"
            ]
            == "bullish"
        )
        assert (
            compute_specialist_consensus_summary({"technical": "bullish", "macro": "bearish", "sentiment": "bearish"})[
                "dominant_bias"
            ]
            == "bearish"
        )
        assert (
            compute_specialist_consensus_summary({"technical": "neutral", "macro": "bullish", "sentiment": "bullish"})[
                "dominant_bias"
            ]
            == "bullish"
        )
        assert (
            compute_specialist_consensus_summary({"technical": "neutral", "macro": "bearish", "sentiment": "bearish"})[
                "dominant_bias"
            ]
            == "bearish"
        )
        bad_biases: Any = "bad-input"
        assert compute_specialist_consensus_summary(bad_biases)["synergy_state"] == "neutral_or_mixed"
        assert "INSTITUTIONAL_ALIGNMENT" in format_specialist_consensus_summary(
            {"synergy_state": "institutional_alignment", "biases": {}, "consensus": "u"}
        )
        assert "CONFLICT" in format_specialist_consensus_summary(
            {"synergy_state": "technical_macro_conflict", "biases": {}, "consensus": "c"}
        )

        council = SpecialistCouncil({"trading": {"risk": {"min_rr_ratio": 1.5}}})
        verdict_buy = council.evaluate(
            "EURUSD",
            "TRENDING",
            {
                "get_macro_bias_score": 0.9,
                "market_regime": "BULLISH",
                "retail_sentiment": {"long_percentage": 20.0},
                "estimated_rr": 2.0,
                "spread_pips": 3.0,
            },
        )
        assert verdict_buy.action == TradeAction.BUY and verdict_buy.is_approved is True
        assert (
            council.evaluate(
                "EURUSD",
                "TREND",
                {
                    "get_macro_bias_score": -0.9,
                    "market_regime": "BEARISH",
                    "retail_sentiment": {"long_percentage": 80.0},
                    "estimated_rr": 2.0,
                },
            ).action
            == TradeAction.SELL
        )
        assert (
            council.evaluate(
                "EURUSD",
                "RANGING",
                {
                    "get_macro_bias_score": 0.0,
                    "market_regime": "RANGING",
                    "retail_sentiment": {"long_percentage": 50.0},
                    "get_technical_indicators_H4": {"adx_14": 30.0},
                },
            ).action
            == TradeAction.HOLD
        )
        assert (
            council.evaluate(
                "EURUSD",
                "RANGING",
                {"get_macro_bias_score": 0.0, "market_regime": "RANGING", "get_technical_indicators_H4": "bad"},
            ).action
            == TradeAction.HOLD
        )
        assert (
            council.evaluate(
                "EURUSD",
                "RANGING",
                {
                    "get_macro_bias_score": 0.0,
                    "market_regime": "RANGING",
                    "get_technical_indicators_H4": {"adx_14": "bad-adx"},
                },
            ).action
            == TradeAction.HOLD
        )
        assert (
            council.evaluate(
                "EURUSD",
                "TREND",
                {"get_macro_bias_score": 0.9, "market_regime": "BULLISH", "news_event_imminent": True},
            ).is_approved
            is False
        )
        assert (
            council.evaluate(
                "EURUSD", "TREND", {"get_macro_bias_score": 0.9, "market_regime": "BULLISH", "estimated_rr": None}
            ).is_approved
            is False
        )
        assert (
            council.evaluate(
                "EURUSD", "TREND", {"get_macro_bias_score": 0.9, "market_regime": "BULLISH", "estimated_rr": 1.0}
            ).is_approved
            is False
        )
        verdict_ovr = council.evaluate(
            "EURUSD",
            "TREND",
            {},
            specialist_overrides={
                "macro": {"bias": "BULLISH", "confidence": 0.9},
                "technical": {"bias": "BULLISH", "confidence": 0.9},
                "news_sentiment": {"bias": "BEARISH", "confidence": 0.5},
                "risk_arbitrator": {"bias": "NEUTRAL", "confidence": 0.9, "veto": False},
                "execution_strategist": {"bias": "NEUTRAL", "confidence": 0.8},
            },
        )
        assert verdict_ovr.action == TradeAction.BUY
        assert (
            SpecialistCouncil.summarize_consensus({"technical": "bullish", "macro": "bearish", "sentiment": "neutral"})[
                "synergy_state"
            ]
            == "technical_macro_conflict"
        )

        # 2. specialist_helpers + reload branches + second_opinion + structured view
        assert sh_mod._get_clock() is clock
        with monkeypatch.context() as mp:
            mp.setattr(
                cbuild_mod,
                "SPECIALIST_PROMPTS",
                {"technical": "Ensure minimum 2:1 Reward-to-Risk", "sentiment": "Base sent"},
            )
            importlib.reload(sh_mod)
            mp.setattr(
                cbuild_mod,
                "SPECIALIST_PROMPTS",
                {"technical": "Other text", "sentiment": "Contrarian Positioning & Crowd Exhaustion Specialist"},
            )
            importlib.reload(sh_mod)
            mp.setattr(cbuild_mod, "SPECIALIST_PROMPTS", {"sentiment": "Only sentiment"})
            importlib.reload(sh_mod)
            mp.setattr(cbuild_mod, "SPECIALIST_PROMPTS", "not-a-dict")
            importlib.reload(sh_mod)
        cbuild_mod.SPECIALIST_PROMPTS.clear()
        cbuild_mod.SPECIALIST_PROMPTS.update(orig_prompts)
        importlib.reload(sh_mod)

        sp = SpecialistPipeline({"trading": {"risk": {"min_rr_ratio": 1.5}}, "scenario_tree": {"enabled": True}})
        sp._specialist_weights_cache = {"weights": None, "ts": None}
        with monkeypatch.context() as mp:
            mp.setattr(
                st_trk_mod,
                "compute_specialist_reliability",
                AsyncMock(
                    return_value={"specialists": {"technical": {"trust_weight": 0.9, "chronically_unreliable": True}}}
                ),
            )
            w1 = await sp._get_specialist_reliability_cached(db_session)
            assert w1["technical"]["trust_weight"] == 0.9
            assert await sp._get_specialist_reliability_cached(db_session) == w1  # cache hit

            sp._specialist_weights_cache = {"weights": None, "ts": None}
            mp.setattr(st_trk_mod, "compute_specialist_reliability", AsyncMock(side_effect=RuntimeError("rel err")))
            w_def = await sp._get_specialist_reliability_cached(db_session)
            assert w_def["macro"]["trust_weight"] == 1.0

            sec_client = SimpleNamespace(classify_json=AsyncMock(return_value=None))
            mp.setattr(sh_mod, "get_client_for_task", lambda *_a, **_kw: sec_client)
            mp.setattr(pc_mod.PromptCompiler, "compile_role_system_prompt", lambda p, **_kw: p)
            ana_obj = SimpleNamespace(
                confluence_factors_json="{bad",
                entry_zone="{bad",
                price_at_analysis=1.10,
                stop_loss=1.09,
                take_profit=1.12,
                decision="buy",
                confluence_score=8,
                priced_in_score=4,
                invalidation="below 1.09",
                rationale="ok",
            )
            so_none = await sp._run_second_opinion_check(db_session, "EURUSD", ana_obj)
            assert so_none["agree"] is False and so_none["disagreement_category"] == "error"

            ana_no_tp = SimpleNamespace(**{**ana_obj.__dict__, "stop_loss": None, "take_profit": None})
            assert (await sp._run_second_opinion_check(db_session, "EURUSD", ana_no_tp))["agree"] is False

            mp.setattr(
                sh_mod,
                "get_client_for_task",
                lambda *_a, **_kw: SimpleNamespace(classify_json=AsyncMock(side_effect=RuntimeError("so err"))),
            )
            assert (await sp._run_second_opinion_check(db_session, "EURUSD", ana_obj))[
                "disagreement_category"
            ] == "error"

        assert "no structured data" in sp._build_structured_specialist_view({}, "technical")
        assert "no structured data" in sp._build_structured_specialist_view(
            {"retail_sentiment": "unavailable"}, "sentiment"
        )
        view_tech = sp._build_structured_specialist_view(
            {
                "get_price_history_H4": [{"high": "bad"}] * 12,
                "get_price_history_H1": {"bars": [{"high": 1.1, "low": 1.0, "close": 1.05} for _ in range(12)]},
                "price_history_D1_recent": {"bars": [{"high": "bad"} for _ in range(12)]},
            },
            "technical",
        )
        assert "summary_extrema" in view_tech
        view_tech_list = sp._build_structured_specialist_view(
            {"get_price_history_H4": [{"high": 1.1, "low": 1.0, "close": 1.05} for _ in range(12)]},
            "technical",
        )
        assert "summary_extrema" in view_tech_list

        # 3. specialist_pipeline + specialist_synthesis
        assert sp_mod._get_clock() is clock
        sp_pipe = SpecialistPipeline({"trading": {"risk": {"min_rr_ratio": 1.5}}, "scenario_tree": {"enabled": True}})
        sp_pipe._specialist_weights_cache = {"weights": None, "ts": None}
        with monkeypatch.context() as mp:
            mp.setattr(
                sp_mod,
                "SPECIALIST_PROMPTS",
                {
                    "technical": "Ensure minimum 2:1 Reward-to-Risk {symbol}",
                    "sentiment": "Sent {symbol}",
                    "macro": "Macro {symbol}",
                },
            )

            class _SpecCli:
                def __init__(self, mode: str = "ok") -> None:
                    self._mode = mode
                    self.role = "unknown_custom_role"
                    self.thinking_level = "high" if mode != "plain" else "off"
                    self.max_tokens = 12000
                    self.thinking_budget = 2000 if mode != "plain" else 0
                    self.capabilities = SimpleNamespace(supports_native_thinking=(mode != "plain"))

                def set_thinking_budget(self, val: int) -> None:
                    self.thinking_budget = val

                async def generate_content(self, **_kw: Any) -> Any:
                    if self._mode == "timeout":
                        raise asyncio.TimeoutError()
                    if self._mode == "raise":
                        raise RuntimeError("spec fail")
                    if self._mode == "large_bad_json":
                        return "x" * 20005
                    return json.dumps(
                        {
                            "directional_bias": "BEARISH" if self._mode == "bear" else "BULLISH",
                            "confidence": "HIGH",
                            "analysis": "dense",
                            "recommended_entry_zone": {"type": "OB"},
                        }
                    )

            class _AttrBudgetCli:
                thinking_level = "medium"
                max_tokens = 8192
                thinking_budget = 1000

                async def generate_content(self, **_kw: Any) -> Any:
                    return "{}"

            mp.setattr(
                sp_mod,
                "get_client_for_task",
                lambda role, _cfg=None: (
                    _SpecCli("ok")
                    if role == "specialist_technical"
                    else (_SpecCli("bear") if role == "specialist_sentiment" else _AttrBudgetCli())
                ),
            )
            mp.setattr(
                sp_mod,
                "get_adaptive_thinking_allocator_cls",
                lambda: SimpleNamespace(get_thinking_budget_for_task=lambda *_a, **_kw: 3000),
            )
            mp.setattr(sp_mod, "clamp_thinking_budget_to_answer_room", lambda b, *_a, **_kw: b)
            mp.setattr(
                cw_mod.ChronicleWriter, "get_condensed_chronicle_bullets", AsyncMock(return_value="- Macro bullet")
            )
            ana_repo_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_active_user_market_intel=AsyncMock(
                        return_value=[
                            {
                                "intel_type": "macro",
                                "directive": "bull",
                                "title": "T",
                                "summary": "S",
                                "affected_symbols_list": ["GBPUSD"],
                            },
                            {
                                "intel_type": "macro",
                                "directive": "bull",
                                "title": "T2",
                                "summary": "S2",
                                "affected_symbols_list": ["EURUSD"],
                            },
                        ]
                    ),
                    set_system_config=AsyncMock(),
                )
            )
            mp.setattr(rp_mod, "ROLE_CAPABILITY_PROFILES", {})
            mp.setattr(pc_mod.PromptCompiler, "compile_role_system_prompt", lambda p, **_kw: p)
            mp.setattr(
                st_trk_mod,
                "compute_specialist_reliability",
                AsyncMock(
                    return_value={
                        "specialists": {
                            "technical": {"trust_weight": 1.0, "chronically_unreliable": True},
                            "sentiment": {"trust_weight": 1.0, "chronically_unreliable": False},
                        }
                    }
                ),
            )
            mp.setattr(
                bb_mod.SubagentBlackboard, "export_distilled_context", lambda _self, max_tokens=600: "BB DISTILLED"
            )
            mp.setattr(
                sc_tree_mod.ScenarioTreeEngine,
                "create_deterministic_tree",
                lambda _self, **_kw: SimpleNamespace(
                    expected_value=1.2,
                    final_decision="BUY",
                    branches={"bull": SimpleNamespace(probability=0.6, reward_risk_ratio=2.0, invalidation_level=1.08)},
                ),
            )
            clock.reset_to_system_time()  # covers non-simulated clock branch in specialist_pipeline!
            bundle_full = {
                "get_technical_indicators_H4": {"indicators": {"close": "bad", "ATR_14": "bad", "RSI_14": "bad"}},
                "get_technical_indicators_D1": "not-dict",
                "get_technical_indicators_H1": {"indicators": "not-dict"},
                "get_technical_indicators": {
                    "indicators": {"price": 1.1, "ATR_14": {"value": 0.01}, "RSI_14": {"value": 55.0}}
                },
                "atr": "bad",
                "confluence_score": "bad",
                "spread_ratio": "bad",
            }
            ctx_full, biases_full, _, _ = await sp_pipe._execute_specialist_debate_pipeline(
                db_session, "EURUSD", bundle_full
            )
            assert (
                "SUBAGENT BLACKBOARD MEMORY" in ctx_full
                and "SCENARIO TREE" in ctx_full
                and biases_full["technical"] == "bullish"
            )

            # Cover Chronicle err + intel err + significant_disagreement with non-simulated clock & failing set_system_config + extract_and_parse_json err + BaseException
            sp_pipe._specialist_weights_cache = {"weights": None, "ts": None}
            mp.setattr(
                cw_mod.ChronicleWriter, "get_condensed_chronicle_bullets", AsyncMock(side_effect=RuntimeError("cw err"))
            )
            ana_repo_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_active_user_market_intel=AsyncMock(side_effect=RuntimeError("int err")),
                    set_system_config=AsyncMock(side_effect=RuntimeError("sc err")),
                )
            )
            mp.setattr(
                sp_mod,
                "SPECIALIST_PROMPTS",
                {
                    "technical": "Ensure minimum 1.50:1 Reward-to-Risk {symbol}",
                    "sentiment": "Contrarian Positioning & Crowd Exhaustion Specialist {symbol}",
                    "macro": "Macro {symbol}",
                },
            )

            class _PlainNoBudgetCli:
                thinking_level = "off"
                max_tokens = "non-int"

                async def generate_content(self, **_kw: Any) -> Any:
                    return "{bad"

            class _NearestCli:
                thinking_level = "high"

                async def generate_content(self, **_kw: Any) -> Any:
                    return json.dumps(
                        {"directional_bias": "NEUTRAL", "confidence": "LOW", "nearest_entry_zone": {"type": "FVG"}}
                    )

            mp.setattr(
                sp_mod,
                "get_client_for_task",
                lambda role, _cfg=None: (
                    _SpecCli("ok")
                    if role == "specialist_technical"
                    else (_SpecCli("bear") if role == "specialist_sentiment" else _NearestCli())
                ),
            )
            ctx_near, _, _, _ = await sp_pipe._execute_specialist_debate_pipeline(
                db_session,
                "EURUSD",
                {
                    "get_technical_indicators_H4": {"indicators": {"close": 1.15, "ATR_14": 0.015, "RSI_14": 60.0}},
                    "atr": 0.012,
                    "confluence_score": 7,
                    "spread_drift": 1.5,
                },
            )
            assert "SPECIALIST REPORTS" in ctx_near

            sp_pipe._specialist_weights_cache = {"weights": None, "ts": None}
            mp.setattr(cw_mod.ChronicleWriter, "get_condensed_chronicle_bullets", AsyncMock(return_value=""))
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: None)
            mp.setattr(sp_mod, "get_adaptive_thinking_allocator_cls", lambda: None)
            mp.setattr(
                sp_mod,
                "get_client_for_task",
                lambda role, _cfg=None: (
                    _SpecCli("ok")
                    if role == "specialist_technical"
                    else (_SpecCli("bear") if role == "specialist_sentiment" else _AttrBudgetCli())
                ),
            )
            await sp_pipe._execute_specialist_debate_pipeline(
                db_session,
                "EURUSD",
                {
                    "market_chronicle": "pre-mc",
                    "user_market_intel": [],
                    "get_technical_indicators_H4": {"indicators": {"close": 1.1}},
                },
            )

            # Cover min_rr 2.0 (311->313), extract_and_parse_json error (243-244), BaseException in gather (329, 365-366, 373)
            sp_pipe_2rr = SpecialistPipeline({"trading": {"risk": {"min_rr_ratio": 2.0}}})
            sp_pipe_2rr._specialist_weights_cache = {"weights": None, "ts": None}
            mp.setattr(
                sp_mod,
                "SPECIALIST_PROMPTS",
                {
                    "technical": "Ensure minimum 2:1 Reward-to-Risk {symbol}",
                    "sentiment": "Sent {symbol}",
                    "macro": "Macro {symbol}",
                },
            )

            class _RawBaseExc(BaseException):
                pass

            class _RawExcCli:
                thinking_level = "off"

                async def generate_content(self, **_kw: Any) -> Any:
                    raise _RawBaseExc("raw base")

            class _ListRespCli:
                thinking_level = "off"

                async def generate_content(self, **_kw: Any) -> Any:
                    return '["list-not-dict"]'

            mp.setattr(
                sp_mod,
                "get_client_for_task",
                lambda role, _cfg=None: (
                    _RawExcCli()
                    if role == "specialist_technical"
                    else (_PlainNoBudgetCli() if role == "specialist_sentiment" else None)
                ),
            )
            with monkeypatch.context() as mp_parse:
                mp_parse.setattr(
                    sp_mod, "extract_and_parse_json", lambda *_a: (_ for _ in ()).throw(ValueError("parse err"))
                )
                ctx_base, biases_base, _, _ = await sp_pipe_2rr._execute_specialist_debate_pipeline(
                    db_session, "EURUSD", {}
                )
                assert biases_base["technical"] == "unavailable" and "SPECIALIST REPORTS" in ctx_base

            # Cover nearest_entry_zone on tech (352) + non-dict list report on tech/sent (348->354, 365-366)
            mp.setattr(
                sp_mod,
                "get_client_for_task",
                lambda role, _cfg=None: (
                    _NearestCli()
                    if role == "specialist_technical"
                    else (_ListRespCli() if role == "specialist_sentiment" else _AttrBudgetCli())
                ),
            )
            ctx_list, biases_list, _, _ = await sp_pipe_2rr._execute_specialist_debate_pipeline(
                db_session, "EURUSD", {}
            )
            assert biases_list["sentiment"] == "unavailable" and "SPECIALIST REPORTS" in ctx_list

            mp.setattr(
                sp_mod,
                "get_client_for_task",
                lambda role, _cfg=None: _ListRespCli() if role == "specialist_technical" else _AttrBudgetCli(),
            )
            with monkeypatch.context() as mp_list:
                mp_list.setattr(sp_mod, "extract_and_parse_json", lambda *_a: ["list-not-dict"])
                ctx_nondict_tech, biases_nondict, _, _ = await sp_pipe_2rr._execute_specialist_debate_pipeline(
                    db_session, "EURUSD", {}
                )
                assert biases_nondict["technical"] == "unavailable" and "SPECIALIST REPORTS" in ctx_nondict_tech

            # Cover timeout, raise, large payload json err, list/dict price history in synthesis, simulated clock
            clock.set_simulated_now(now)
            mp.setattr(
                sp_mod,
                "SPECIALIST_PROMPTS",
                {
                    "technical": "Ensure minimum 1.50:1 Reward-to-Risk {symbol}",
                    "sentiment": "Sent {symbol}",
                    "macro": "Macro {symbol}",
                },
            )
            mp.setattr(
                sp_mod,
                "get_client_for_task",
                lambda role, _cfg=None: (
                    _SpecCli("timeout")
                    if role == "specialist_technical"
                    else (_SpecCli("raise") if role == "specialist_sentiment" else _SpecCli("large_bad_json"))
                ),
            )
            bundle_hist = {"get_price_history_H4": {"bars": [{"close": 1.15}]}}
            ctx_err, biases_err, _, _ = await sp_pipe._execute_specialist_debate_pipeline(
                db_session, "EURUSD", bundle_hist
            )
            assert biases_err["technical"] == "unavailable" and "SPECIALIST REPORTS" in ctx_err

            # Cover outer exception in specialist_pipeline
            mp.setattr(
                sp_mod, "get_client_for_task", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("cli boom"))
            )
            ctx_outer, b_outer, _, _ = await sp_pipe._execute_specialist_debate_pipeline(db_session, "EURUSD", {})
            assert ctx_outer == "" and b_outer == {}

        # Direct synthesize_specialist_reports edge cases: list price_history, Blackboard empty/fail, ScenarioTree off/0-price/fail
        sp_pipe._specialist_weights_cache = {"weights": None, "ts": None}
        with monkeypatch.context() as mp:
            mp.setattr(st_trk_mod, "compute_specialist_reliability", AsyncMock(return_value={"specialists": {}}))
            mp.setattr(bb_mod.SubagentBlackboard, "export_distilled_context", lambda _self, max_tokens=600: "")
            mp.setattr(
                sc_tree_mod.ScenarioTreeEngine,
                "create_deterministic_tree",
                lambda _self, **_kw: SimpleNamespace(
                    expected_value=1.0,
                    final_decision="BUY",
                    branches={"bull": SimpleNamespace(probability=0.5, reward_risk_ratio=1.5, invalidation_level=1.0)},
                ),
            )
            s_empty_bb = await ss_mod.synthesize_specialist_reports(
                sp_pipe,
                session=db_session,
                symbol="EURUSD",
                raw_bundle_data="non-dict-bundle",
                tech_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                sent_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                macro_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                specialist_biases={"technical": "neutral", "sentiment": "neutral", "macro": "neutral"},
                specialist_trust={},
                consensus_summary={"formatted_summary": "SUM"},
                extra_context_str="BASE",
            )
            assert "BASE" in s_empty_bb
            s_zero_atr = await ss_mod.synthesize_specialist_reports(
                sp_pipe,
                session=db_session,
                symbol="EURUSD",
                raw_bundle_data={
                    "get_technical_indicators_H4": {"indicators": {"close": 1.1, "ATR_14": "0", "RSI_14": 50.0}},
                    "get_technical_indicators_D1": {"indicators": {"ATR_14": 0.01, "RSI_14": 55.0}},
                    "spread_drift": 1.1,
                },
                tech_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                sent_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                macro_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                specialist_biases={"technical": "neutral", "sentiment": "neutral", "macro": "neutral"},
                specialist_trust={},
                consensus_summary={"formatted_summary": "SUM"},
                extra_context_str="BASE",
            )
            assert "SCENARIO TREE" in s_zero_atr
            s_list_hist = await ss_mod.synthesize_specialist_reports(
                sp_pipe,
                session=db_session,
                symbol="EURUSD",
                raw_bundle_data={"get_price_history_H4": ["bad-bar"], "get_price_history_H1": [{"close": 1.2}]},
                tech_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                sent_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                macro_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                specialist_biases={"technical": "neutral", "sentiment": "neutral", "macro": "neutral"},
                specialist_trust={},
                consensus_summary={"formatted_summary": "SUM"},
                extra_context_str="BASE",
            )
            assert "SCENARIO TREE" in s_list_hist
            s_no_hist = await ss_mod.synthesize_specialist_reports(
                sp_pipe,
                session=db_session,
                symbol="EURUSD",
                raw_bundle_data={"get_price_history_H4": "not-list-or-dict"},
                tech_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                sent_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                macro_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                specialist_biases={"technical": "neutral", "sentiment": "neutral", "macro": "neutral"},
                specialist_trust={},
                consensus_summary={"formatted_summary": "SUM"},
                extra_context_str="BASE",
            )
            assert "SCENARIO TREE" not in s_no_hist
            s_zero_close = await ss_mod.synthesize_specialist_reports(
                sp_pipe,
                session=db_session,
                symbol="EURUSD",
                raw_bundle_data={
                    "get_technical_indicators_H4": {"indicators": {"close": 0}},
                    "get_technical_indicators_D1": {"indicators": {}},
                    "get_price_history_H4": {"bars": [{"close": 1.1}]},
                },
                tech_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                sent_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                macro_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                specialist_biases={"technical": "neutral", "sentiment": "neutral", "macro": "neutral"},
                specialist_trust={},
                consensus_summary={"formatted_summary": "SUM"},
                extra_context_str="BASE",
            )
            assert "SCENARIO TREE" in s_zero_close
            sp_pipe_off = SpecialistPipeline({"scenario_tree": {"enabled": False}})
            sp_pipe_off._specialist_weights_cache = {"weights": None, "ts": None}
            s_off = await ss_mod.synthesize_specialist_reports(
                sp_pipe_off,
                session=db_session,
                symbol="EURUSD",
                raw_bundle_data={},
                tech_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                sent_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                macro_res={"directional_bias": "NEUTRAL", "confidence": "LOW"},
                specialist_biases={"technical": "neutral", "sentiment": "neutral", "macro": "neutral"},
                specialist_trust={},
                consensus_summary={"formatted_summary": "SUM"},
                extra_context_str="BASE",
            )
            assert "SCENARIO TREE" not in s_off
            mp.setattr(bb_mod, "SubagentBlackboard", lambda *_a: (_ for _ in ()).throw(RuntimeError("bb fail")))
            mp.setattr(sc_tree_mod, "ScenarioTreeEngine", lambda *_a: (_ for _ in ()).throw(RuntimeError("st fail")))
            s_out = await ss_mod.synthesize_specialist_reports(
                sp_pipe,
                session=db_session,
                symbol="EURUSD",
                raw_bundle_data={
                    "get_price_history_H4": [{"close": 1.1}],
                    "get_technical_indicators_H4": {"indicators": {}},
                },
                tech_res="raw str report",
                sent_res={"directional_bias": "NEUTRAL", "confidence": "LOW", "status": "FAILED"},
                macro_res={"directional_bias": "NEUTRAL", "confidence": "LOW", "status": "FAILED"},
                specialist_biases={"technical": "neutral", "sentiment": "neutral", "macro": "neutral"},
                specialist_trust={},
                consensus_summary={"formatted_summary": "SUM"},
                extra_context_str="BASE",
            )
            assert "BASE" in s_out

        # 4. verifiers
        clock.set_simulated_now(now)
        ver = VerifierService({"data_quality": {"max_stage2_brief_age_hours": 10.0}})
        assert ver_mod._get_clock() is clock

        ana_repo_mod.register_analysis_data_port_factory(lambda _s: None)
        assert await ver._get_symbol_sl_streak(db_session, "EURUSD") == 0
        assert (await ver._check_minimum_data_quality(db_session, "EURUSD"))[0] is False
        assert (await ver._verify_data_currency(db_session, "EURUSD"))[0] is False
        assert (await ver._check_data_coherence_for_analysis(db_session, "EURUSD"))[0] is False

        # Brief freshness variants (degraded, bad JSON, >2x stale, >1x aging, 0.7..1x, None)
        b_stale = SimpleNamespace(
            generated_at=(now - timedelta(hours=25)).replace(tzinfo=None),
            structured_json=json.dumps({"_data_quality_degraded": True, "_degradation_reasons": ["r1"]}),
        )
        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: SimpleNamespace(get_latest_fundamental_brief_entity=AsyncMock(return_value=b_stale))
        )
        halt_res, _, blk_stale = await ver._check_brief_freshness_and_quality(db_session, "EURUSD", now)
        assert halt_res is not None and halt_res["skipped_by_brief_staleness"] is True and blk_stale

        b_aging = SimpleNamespace(generated_at=now - timedelta(hours=12), structured_json="{bad")
        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: SimpleNamespace(get_latest_fundamental_brief_entity=AsyncMock(return_value=b_aging))
        )
        ok_ag, _, blk_ag = await ver._check_brief_freshness_and_quality(db_session, "EURUSD", now)
        assert ok_ag is None and blk_ag

        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: SimpleNamespace(get_latest_fundamental_brief_entity=AsyncMock(return_value=None))
        )
        halt_none, _, _ = await ver._check_brief_freshness_and_quality(db_session, "EURUSD", now)
        assert halt_none is not None and halt_none["skipped_no_brief"] is True

        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: SimpleNamespace(get_latest_fundamental_brief_entity=AsyncMock(return_value=[]))
        )
        ok_falsy, _, _ = await ver._check_brief_freshness_and_quality(db_session, "EURUSD", now)
        assert ok_falsy is None

        # SSVP coherence branches (None brief, <warning, warning..sync_trigger, >= sync_trigger + non-simulated monitor persist & mon_port None, exception)
        with monkeypatch.context() as mp:
            mp.setattr(
                ecds_mod, "get_cds_thresholds", lambda _cfg: {"warning": 0.3, "sync_trigger": 0.5, "block_buysell": 0.8}
            )
            assert await ver._compute_ssvp_coherence(db_session, "EURUSD", None) == ""
            mp.setattr(ecds_mod, "compute_composite_cds", AsyncMock(return_value=(0.1, {"d": 0})))
            b_ssvp = SimpleNamespace(structured_json=json.dumps({"macro_bias": "bullish"}))
            assert await ver._compute_ssvp_coherence(db_session, "EURUSD", b_ssvp) == ""

            mp.setattr(ecds_mod, "compute_composite_cds", AsyncMock(return_value=(0.4, {"d": 1})))
            assert await ver._compute_ssvp_coherence(db_session, "EURUSD", b_ssvp) != ""

            clock.reset_to_system_time()
            mp.setattr(ver_mod, "get_session", lambda: _scope_for(db_session))
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: None)
            mp.setattr(ecds_mod, "compute_composite_cds", AsyncMock(return_value=(0.85, {"d": 2})))
            assert await ver._compute_ssvp_coherence(db_session, "EURUSD", b_ssvp) != ""

            ana_repo_mod.register_analysis_data_port_factory(lambda _s: SimpleNamespace(set_system_config=AsyncMock()))
            assert await ver._compute_ssvp_coherence(db_session, "EURUSD", b_ssvp) != ""

            mp.setattr(ecds_mod, "compute_composite_cds", AsyncMock(side_effect=RuntimeError("cds err")))
            assert await ver._compute_ssvp_coherence(db_session, "EURUSD", b_ssvp) == ""

        clock.set_simulated_now(now)

        # SL streak, min data quality, data currency, coherence checks
        class _VerDataPort:
            def __init__(
                self,
                *,
                sl_rows: list[dict[str, Any]] | None = None,
                bars: Any = None,
                d1_inds: Any = None,
                atr_row: Any = None,
                atr_second: Any = None,
            ) -> None:
                self._sl = sl_rows if sl_rows is not None else [{"exit_reason": "sl_hit"}, {"exit_reason": "tp_hit"}]
                self._bars = bars
                self._d1 = d1_inds
                self._atr1 = atr_row
                self._atr2 = atr_second
                self._atr_calls = 0

            async def get_paper_trades(self, **_kw: Any) -> list[dict[str, Any]]:
                return self._sl

            async def get_ohlcv_bars_window(self, **_kw: Any) -> Any:
                return self._bars

            async def get_ohlcv_bars(self, *_a: Any, **_kw: Any) -> Any:
                return self._bars

            async def get_latest_indicators_batch(self, **_kw: Any) -> Any:
                return self._d1

            async def get_latest_indicator(self, *_a: Any, **_kw: Any) -> Any:
                self._atr_calls += 1
                return self._atr1 if self._atr_calls == 1 else self._atr2

        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: _VerDataPort(sl_rows=[{"exit_reason": "sl_hit"}] * 3, bars=[], d1_inds=[])
        )
        assert await ver._get_symbol_sl_streak(db_session, "EURUSD") == 3
        ana_repo_mod.register_analysis_data_port_factory(lambda _s: _VerDataPort(bars=[], d1_inds=[]))
        assert await ver._get_symbol_sl_streak(db_session, "EURUSD") == 1
        assert (await ver._check_minimum_data_quality(db_session, "EURUSD")) == (
            False,
            "No price data available for EURUSD",
        )

        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: _VerDataPort(bars=[{"timestamp": (now - timedelta(hours=1)).replace(tzinfo=None)}], d1_inds=[])
        )
        assert (await ver._check_minimum_data_quality(db_session, "EURUSD")) == (
            False,
            "No D1 technical indicators available for EURUSD",
        )

        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: _VerDataPort(
                bars=[{"timestamp": (now - timedelta(hours=1)).replace(tzinfo=None)}], d1_inds=[{"rsi": 50}]
            )
        )
        assert (await ver._check_minimum_data_quality(db_session, "EURUSD")) == (True, "ok")

        # weekend exempt vs stale currency + naive clock branch
        sat_dt = datetime(2026, 9, 5, 12, 0, tzinfo=timezone.utc)
        clock.set_simulated_now(sat_dt)
        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: _VerDataPort(bars=[{"timestamp": sat_dt - timedelta(hours=99)}])
        )
        assert (await ver._verify_data_currency(db_session, "EURUSD")) == (True, "ok")
        assert (await ver._verify_data_currency(db_session, "BTCUSD"))[0] is False

        with monkeypatch.context() as mp:
            mp.setattr(
                ver_mod,
                "_get_clock",
                lambda: SimpleNamespace(now=lambda: now.replace(tzinfo=None), is_simulated=lambda: True),
            )
            ana_repo_mod.register_analysis_data_port_factory(
                lambda _s: _VerDataPort(
                    bars=[{"timestamp": (now - timedelta(hours=1)).replace(tzinfo=None)}],
                    atr_row={"value_json": '{"atr": 0.01}', "timestamp": now},
                    atr_second={"value_json": '{"atr": 0.01}', "timestamp": now},
                )
            )
            mp.setattr(dv_mod, "check_data_coherence", AsyncMock(return_value={"coherent": True, "issues": []}))
            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(get_latest_vix=AsyncMock(return_value={"date": now - timedelta(days=1)}))
            )
            assert (await ver._verify_data_currency(db_session, "EURUSD")) == (True, "ok")
            assert (await ver._check_data_coherence_for_analysis(db_session, "EURUSD")) == (True, "ok")

        clock.set_simulated_now(now)
        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: _VerDataPort(bars=[{"timestamp": now - timedelta(hours=1)}])
        )
        assert (await ver._verify_data_currency(db_session, "EURUSD")) == (True, "ok")

        # data coherence branches
        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: _VerDataPort(atr_row={"value_json": "0", "timestamp": now})
        )
        assert (await ver._check_data_coherence_for_analysis(db_session, "EURUSD"))[0] is False

        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: _VerDataPort(atr_row={"value_json": "{bad", "timestamp": now})
        )
        assert (await ver._check_data_coherence_for_analysis(db_session, "EURUSD"))[0] is False

        with monkeypatch.context() as mp:
            mp.setattr(dv_mod, "check_data_coherence", AsyncMock(return_value={"coherent": False, "issues": ["gap"]}))
            ana_repo_mod.register_analysis_data_port_factory(
                lambda _s: _VerDataPort(atr_row={"value_json": '{"atr": 0.01}', "timestamp": now})
            )
            assert (await ver._check_data_coherence_for_analysis(db_session, "EURUSD"))[0] is False

            mp.setattr(dv_mod, "check_data_coherence", AsyncMock(return_value={"coherent": True, "issues": []}))
            ana_repo_mod.register_analysis_data_port_factory(
                lambda _s: _VerDataPort(atr_row={"value_json": '{"atr": 0.01}', "timestamp": now}, atr_second=None)
            )
            assert "No ATR_14" in (await ver._check_data_coherence_for_analysis(db_session, "EURUSD"))[1]

            ana_repo_mod.register_analysis_data_port_factory(
                lambda _s: _VerDataPort(
                    atr_row={
                        "value_json": '{"atr": 0.01}',
                        "timestamp": (now - timedelta(hours=200)).replace(tzinfo=None),
                    },
                    atr_second={
                        "value_json": '{"atr": 0.01}',
                        "timestamp": (now - timedelta(hours=200)).replace(tzinfo=None),
                    },
                )
            )
            assert "SL validation" in (await ver._check_data_coherence_for_analysis(db_session, "EURUSD"))[1]

            ana_repo_mod.register_analysis_data_port_factory(
                lambda _s: _VerDataPort(
                    atr_row={"value_json": '{"atr": 0.01}', "timestamp": now},
                    atr_second={"value_json": '{"atr": 0.01}', "timestamp": now},
                )
            )
            macro_port_mod.register_macro_data_port_factory(lambda _s: None)
            assert "No VIX" in (await ver._check_data_coherence_for_analysis(db_session, "EURUSD"))[1]

            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(get_latest_vix=AsyncMock(return_value={"date": date(2026, 8, 1)}))
            )
            assert (
                "risk assessment unreliable" in (await ver._check_data_coherence_for_analysis(db_session, "EURUSD"))[1]
            )

            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_latest_vix=AsyncMock(return_value={"date": (now - timedelta(days=1)).replace(tzinfo=None)})
                )
            )
            assert (await ver._check_data_coherence_for_analysis(db_session, "EURUSD")) == (True, "ok")
    finally:
        clock.reset_to_system_time()
        _restore_ports()
