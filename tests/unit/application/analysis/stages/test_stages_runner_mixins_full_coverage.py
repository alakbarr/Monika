"""100% branch and statement coverage for per_asset/runner_mixins/."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

import monika.application.analysis.calculators.intraday_level_optimizer as ilo_mod
import monika.application.analysis.calculators.invariant_calculator as inv_mod
import monika.application.analysis.calculators.technical_regime_calculator as trc_mod
import monika.application.analysis.calculators.timesfm_alpha as timesfm_mod
import monika.application.analysis.calculators.unified_threshold_calculator as utc_mod
import monika.application.analysis.event_broadcaster as eb_mod
import monika.application.analysis.memory.chronicle_writer as cw_mod
import monika.application.analysis.memory.decision_log as dl_mod
import monika.application.analysis.memory.layered_memory as lm_mod
import monika.application.analysis.memory.working_scratchpad as wsp_mod
import monika.application.analysis.prompt.prompt_assembler as pa_mod
import monika.application.analysis.prompt.prompt_compiler as pc_mod
import monika.application.analysis.stages.per_asset.runner as runner_mod
import monika.application.analysis.stages.per_asset.runner_mixins.base as base_mod
import monika.application.analysis.stages.per_asset.runner_mixins.batch_orchestrator as bo_mod
import monika.application.analysis.stages.per_asset.runner_mixins.single_asset as sa_mod
import monika.application.analysis.stages.per_asset.runner_mixins.single_asset_helpers as sah_mod
import monika.application.analysis.stages.preflight_gate as pf_mod
import monika.application.analysis.tools.tool_executor as te_mod
import monika.application.analysis.validators.adjudication_verifier as av_mod
import monika.application.analysis.validators.cross_timeframe_gate as ctf_mod
import monika.application.analysis.validators.in_harness_grounding as ihg_mod
import monika.application.analysis.validators.output_verifier as ov_mod
import monika.application.analytics.analysis_tracker as at_mod
import monika.application.benchmark.trade_trajectory_logger as ttl_mod
from monika.application.bootstrap import ensure_infra_ports_registered
import monika.application.calibration.confidence_calibrator as cc_mod
import monika.application.calibration.prescreen_calibrator as pcal_mod
import monika.core.primitives.clock as clock
import monika.core.primitives.decision_primitives as decision_mod
import monika.domain.market.currency_utils as cu_mod
import monika.domain.market.instrument_identity as ii_mod
import monika.domain.market.session_info as si_mod
import monika.domain.ports.analysis_repository as ana_port_mod
import monika.domain.ports.macro_data_port as macro_port_mod
import monika.domain.ports.memory_store_port as mem_port_mod
import monika.domain.ports.runtime_ports as rt_port_mod


def _restore_ports() -> None:
    ensure_infra_ports_registered()


def _make_runner(settings: dict[str, Any] | None = None) -> runner_mod.PerAssetRunner:
    r = runner_mod.PerAssetRunner.__new__(runner_mod.PerAssetRunner)
    r.settings = settings or {"trading": {"symbols": ["EURUSD"]}, "analysis": {}}
    r.always_open_assets = {"BTCUSD"}
    r.asset_universe = list(r.settings.get("trading", {}).get("symbols", ["EURUSD"]))
    r.run_parallel = bool(r.settings.get("analysis", {}).get("run_parallel", False))
    r._min_reanalysis_minutes = 60
    r._last_analysis_time = {}
    cli = SimpleNamespace(
        model="primary-m",
        role="stage2_per_asset",
        verification_ledger=SimpleNamespace(get_last_execution=lambda _k: None),
    )
    r.client = cli
    r.primary_client = cli
    r.secondary_client = SimpleNamespace(model="sec-m", role="stage2_secondary")
    r.session_trigger_client = SimpleNamespace(model="trig-m", role="stage2_trigger")
    r.mt5_client = None
    r._prescreen_client = SimpleNamespace(
        thinking_budget=100,
        thinking_level="low",
        classify_json=AsyncMock(return_value={"decision": "YES", "opportunity_score": 8, "reason": "go"}),
    )
    r.last_brief_summary = ""
    return r


@asynccontextmanager
async def _scope_for(db_session: Any):
    yield db_session


@pytest.mark.asyncio
async def test_runner_base_recovery_and_batch_orchestrator_full(
    monkeypatch: pytest.MonkeyPatch, db_session: Any
) -> None:
    now = datetime(2026, 9, 4, 14, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(now)
    try:
        assert base_mod._get_asyncio() is asyncio
        runner = _make_runner(
            {
                "trading": {"symbols": ["EURUSD", "GBPUSD"], "per_asset_cooldown_seconds": 1},
                "analysis": {"run_parallel": False},
            }
        )

        # 1. Recovery mixin: data_port None, Tier 1 (success / raise), Tier 2 (regex & literals), Tier 3 (synthetic & raise)
        ana_port_mod.register_analysis_data_port_factory(lambda _s: None)
        assert (
            await runner._recover_missing_analysis(db_session, "EURUSD", "u", {}, SimpleNamespace(), "s", [], now)
            is None
        )

        class _RecPort:
            def __init__(self, *, ent_seq: list[Any] | None = None, synth_fail: bool = False) -> None:
                self._seq = list(ent_seq) if ent_seq is not None else []
                self._synth_fail = synth_fail
                self.created: list[dict[str, Any]] = []

            async def get_latest_asset_analysis_entity(self, **_kw: Any) -> Any:
                return self._seq.pop(0) if self._seq else None

            async def create_asset_analysis_entity(self, payload: dict[str, Any]) -> Any:
                if self._synth_fail:
                    raise RuntimeError("synth db fail")
                self.created.append(payload)
                return SimpleNamespace(id=777, **payload)

        found_ent = SimpleNamespace(id=101, decision="buy", confidence=0.7)
        ana_port_mod.register_analysis_data_port_factory(lambda _s: _RecPort(ent_seq=[found_ent]))
        cli_t1 = SimpleNamespace(run_agent_from_messages=AsyncMock(return_value={"success": True}))
        got_t1 = await runner._recover_missing_analysis(
            db_session,
            "EURUSD",
            "u",
            {"recent_messages": [{"role": "user", "content": "hi"}], "tool_calls_made": 1},
            cli_t1,
            "sys",
            [],
            now,
            prefetch_satisfied_tools={"get_vix"},
        )
        assert got_t1 is found_ent

        cli_t1_boom = SimpleNamespace(model="m", run_agent_from_messages=AsyncMock(side_effect=RuntimeError("t1 err")))
        cli_t1_fail = SimpleNamespace(model="m", run_agent_from_messages=AsyncMock(return_value={"success": False}))
        with monkeypatch.context() as mp:

            class _FakeRecoveryTE:
                mode = "ok"

                def __init__(self, *_a: Any, **_kw: Any) -> None:
                    pass

                async def _tool_submit_asset_analysis(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
                    if self.mode == "raise":
                        raise RuntimeError("t2 boom")
                    if self.mode == "empty":
                        return {}
                    return {"status": "recorded", "id": 202}

            mp.setattr(te_mod, "ToolExecutor", _FakeRecoveryTE)
            for snippet in (
                "action=buy",
                '{"decision": "buy"}',
                '{"decision": "sell"}',
                '{"decision": "avoid"}',
                '{"decision": "wait"}',
            ):
                ana_port_mod.register_analysis_data_port_factory(
                    lambda _s: _RecPort(ent_seq=[SimpleNamespace(id=202, decision="wait")])
                )
                ent = await runner._recover_missing_analysis(
                    db_session,
                    "EURUSD",
                    "u",
                    {"final_text": snippet},
                    cli_t1_boom if snippet == "action=buy" else cli_t1_fail,
                    "sys",
                    [],
                    now,
                )
                assert ent is not None and ent.id == 202

            _FakeRecoveryTE.mode = "empty"
            ana_port_mod.register_analysis_data_port_factory(lambda _s: _RecPort(ent_seq=[]))
            tier3_ent = await runner._recover_missing_analysis(
                db_session,
                "EURUSD",
                "u",
                {"final_text": "**decision**: wait"},
                cli_t1_fail,
                "sys",
                [],
                now,
            )
            assert tier3_ent is not None and tier3_ent.id == 777

            _FakeRecoveryTE.mode = "raise"
            ana_port_mod.register_analysis_data_port_factory(lambda _s: _RecPort(ent_seq=[], synth_fail=True))
            assert (
                await runner._recover_missing_analysis(
                    db_session,
                    "EURUSD",
                    "u",
                    {"final_text": '{"decision": "sell"}'},
                    cli_t1_fail,
                    "sys",
                    [],
                    now,
                )
                is None
            )

        # 2. batch_orchestrator: _fetch_stage1_confidence, _log, run_all
        with monkeypatch.context() as mp:
            ana_port_mod.register_analysis_data_port_factory(lambda _s: None)
            mp.setattr(cc_mod, "get_calibrated_confidence", AsyncMock(return_value=0.5))
            assert await runner._fetch_stage1_confidence(db_session) == 0.5

            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(get_latest_fundamental_brief=AsyncMock(return_value={"confidence": 0.8}))
            )
            mp.setattr(cc_mod, "get_calibrated_confidence", AsyncMock(return_value=0.72))
            assert await runner._fetch_stage1_confidence(db_session) == 0.72

            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(get_latest_fundamental_brief=AsyncMock(side_effect=RuntimeError("db err")))
            )
            assert await runner._fetch_stage1_confidence(db_session) == 0.5

            mem_port_mod.register_memory_store_port_factory(lambda _s: None)
            await runner._log(db_session, "no-port")
            log_port = SimpleNamespace(log_activity=AsyncMock())
            mem_port_mod.register_memory_store_port_factory(lambda _s: log_port)
            await runner._log(db_session, "ok-log", category="analysis")
            log_port.log_activity.assert_awaited_once()
            mem_port_mod.register_memory_store_port_factory(
                lambda _s: SimpleNamespace(log_activity=AsyncMock(side_effect=RuntimeError("log err")))
            )
            await runner._log(db_session, "err-log")

            runner_empty = _make_runner({"trading": {"symbols": []}})
            runner_empty.asset_universe = []
            assert await runner_empty.run_all(lambda: _scope_for(db_session), symbols=[]) == {}

            fast_aio = SimpleNamespace(sleep=AsyncMock(), gather=asyncio.gather)
            mp.setattr(bo_mod, "_get_asyncio", lambda: fast_aio)
            mp.setattr(eb_mod, "emit_analysis_event", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ev fail")))
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(get_latest_fundamental_brief=AsyncMock(return_value={"confidence": 0.8}))
            )
            mp.setattr(
                runner,
                "run_one",
                AsyncMock(
                    side_effect=[{"symbol": "EURUSD", "decision": "wait", "input_tokens": 5}, RuntimeError("sym fail")]
                ),
            )
            res_seq = await runner.run_all(
                lambda: _scope_for(db_session),
                symbols=["EURUSD", "GBPUSD"],
                extra_context="EXT",
                per_symbol_contexts={"EURUSD": "P1"},
                is_secondary=True,
                use_session_trigger_client=True,
                skip_cooldown=True,
                bypass_prescreen=True,
                user_market_intel=[
                    {
                        "id": 1,
                        "intel_type": "macro",
                        "title": "T",
                        "summary": "S",
                        "affected_symbols": "GBPUSD, USDJPY",
                        "full_content": "Full",
                    },
                    {"id": 2, "intel_type": "geo", "title": "T2", "summary": "S2", "affected_symbols": ["ALL"]},
                    {"id": 3, "intel_type": "fx", "title": "T3", "summary": "S3", "affected_symbols": ["AUDUSD"]},
                ],
            )
            assert res_seq["EURUSD"]["decision"] == "wait" and res_seq["GBPUSD"]["decision"] == "error"

            runner.run_parallel = True
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(get_latest_fundamental_brief=AsyncMock(return_value=None))
            )
            mp.setattr(eb_mod, "emit_analysis_event", lambda *_a, **_kw: None)
            mp.setattr(
                runner,
                "run_one",
                AsyncMock(side_effect=[{"symbol": "EURUSD", "decision": "buy"}, RuntimeError("par err")]),
            )
            res_par = await runner.run_all(
                lambda: _scope_for(db_session),
                symbols=["EURUSD", "GBPUSD"],
                user_market_intel=[
                    {"id": 9, "intel_type": "fx", "title": "T9", "summary": "S9", "affected_symbols": ["AUDUSD"]}
                ],
            )
            assert res_par["EURUSD"]["decision"] == "buy" and res_par["GBPUSD"]["decision"] == "error"

            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(get_latest_fundamental_brief=AsyncMock(side_effect=RuntimeError("b err")))
            )
            mp.setattr(runner, "run_one", AsyncMock(return_value={"symbol": "EURUSD", "decision": "wait"}))
            res_par2 = await runner.run_all(lambda: _scope_for(db_session), symbols=["EURUSD"])
            assert res_par2["EURUSD"]["decision"] == "wait"
    finally:
        clock.reset_to_system_time()
        _restore_ports()


@pytest.mark.asyncio
async def test_runner_prescreen_full(monkeypatch: pytest.MonkeyPatch, db_session: Any) -> None:
    now = datetime(2026, 9, 4, 14, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(now)
    try:
        runner = _make_runner({"trading": {"always_open_assets": ["BTCUSD"]}, "analysis": {}})
        with monkeypatch.context() as mp:

            class _PrePort:
                def __init__(
                    self,
                    *,
                    m15_now: Any = None,
                    m15_then: Any = None,
                    ind_map: dict[tuple[str, str], Any] | None = None,
                    open_pos: list[dict[str, Any]] | None = None,
                    recent_ana: list[dict[str, Any]] | None = None,
                    brief: Any = None,
                    sr_zones: Any = None,
                    swings: Any = None,
                    raise_on: set[str] | None = None,
                ) -> None:
                    self._m15_now = m15_now or []
                    self._m15_then = m15_then if m15_then is not None else self._m15_now
                    self._inds = ind_map or {}
                    self._open_pos = open_pos or []
                    self._recent = recent_ana or []
                    self._brief = brief
                    self._sr = sr_zones
                    self._sw = swings
                    self._raise = raise_on or set()

                async def get_ohlcv_bars(
                    self, _sym: str, _tf: str, limit: int = 2, as_of: Any = None
                ) -> list[dict[str, Any]]:
                    if "ohlcv" in self._raise:
                        raise RuntimeError("ohlcv fail")
                    if as_of is not None and as_of < now:
                        return self._m15_then
                    return self._m15_now

                async def get_latest_indicator(self, _sym: str, tf: str, name: str) -> Any:
                    if "ind" in self._raise:
                        raise RuntimeError("ind fail")
                    return self._inds.get((tf, name))

                async def get_open_positions(self, limit: int = 100) -> list[dict[str, Any]]:
                    if "pos" in self._raise:
                        raise RuntimeError("pos fail")
                    return self._open_pos

                async def get_recent_analyses(self, **_kw: Any) -> list[dict[str, Any]]:
                    return self._recent

                async def get_latest_fundamental_brief(self, **_kw: Any) -> Any:
                    if "brief" in self._raise:
                        raise RuntimeError("brief err")
                    return self._brief

                async def get_sr_zones(self, **_kw: Any) -> Any:
                    if "sr" in self._raise:
                        raise RuntimeError("sr fail")
                    return self._sr

                async def get_swing_points(self, **_kw: Any) -> Any:
                    return self._sw

            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_latest_vix=AsyncMock(return_value={"close": 15.0}),
                    get_economic_calendar=AsyncMock(return_value=[]),
                    get_news_items_window=AsyncMock(return_value=[]),
                )
            )
            mp.setattr(
                pcal_mod,
                "compute_prescreen_skip_quality",
                AsyncMock(
                    return_value={
                        "local_heuristic": {"false_skip_rate_pct": 10.0},
                        "llm_prescreen": {"false_skip_rate_pct": 10.0},
                    }
                ),
            )
            mp.setattr(pc_mod.PromptCompiler, "compile_role_system_prompt", lambda p, **_kw: p)
            mp.setattr(decision_mod, "build_prescreen_questions", lambda _sym: "Q")

            # Force analyze on >= 0.75x ATR M15 move + < 0.75x small move + missing M15 + missing ATR + exception
            runner._last_analysis_time = {"EURUSD": now - timedelta(minutes=20)}
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(
                    m15_now=[{"close": 1.115}],
                    m15_then=[{"close": 1.100}],
                    ind_map={("H4", "ATR_14"): {"value_json": json.dumps({"value": 0.01})}},
                )
            )
            ok_sp, msg_sp = await runner._run_prescreen(db_session, "EURUSD")
            assert ok_sp is True and "force ANALYZE" in msg_sp

            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(
                    m15_now=[{"close": 1.101}],
                    m15_then=[{"close": 1.100}],
                    ind_map={("H4", "ATR_14"): {"value_json": json.dumps({"value": 0.01})}},
                )
            )
            assert (await runner._run_prescreen(db_session, "EURUSD")) == (True, "go")
            ana_port_mod.register_analysis_data_port_factory(lambda _s: _PrePort(m15_now=[]))
            assert (await runner._run_prescreen(db_session, "EURUSD")) == (True, "go")
            ana_port_mod.register_analysis_data_port_factory(lambda _s: _PrePort(m15_now=[{"close": 1.1}], ind_map={}))
            assert (await runner._run_prescreen(db_session, "EURUSD")) == (True, "go")
            ana_port_mod.register_analysis_data_port_factory(lambda _s: _PrePort(raise_on={"ohlcv", "pos"}))
            assert (await runner._run_prescreen(db_session, "EURUSD")) == (True, "go")

            # Flat-market WAIT reuse: H4 ATR_14, H1 ATR, raw_created None (81->121), price_now None (91->121), atr_row None (100->121), open_pos present, old WAIT
            runner._last_analysis_time = {}
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(
                    m15_now=[{"close": 1.1005}],
                    ind_map={("H4", "ATR_14"): {"value_json": json.dumps({"value": 0.02})}},
                    recent_ana=[
                        {
                            "decision": "wait",
                            "created_at": (now - timedelta(minutes=20)).replace(tzinfo=None),
                            "price_at_analysis": 1.100,
                        }
                    ],
                )
            )
            assert (await runner._run_prescreen(db_session, "EURUSD"))[0] is False

            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(
                    m15_now=[{"close": 1.1005}],
                    ind_map={("H1", "ATR"): {"value_json": "0.02"}},
                    recent_ana=[
                        {"decision": "wait", "created_at": now - timedelta(minutes=10), "price_at_analysis": 1.100}
                    ],
                )
            )
            assert (await runner._run_prescreen(db_session, "EURUSD"))[0] is False

            # raw_created None (81->121), price_now None (91->121), atr_row None (100->121)
            ana_port_mod.register_analysis_data_port_factory(lambda _s: _PrePort(recent_ana=[{"decision": "wait"}]))
            assert (await runner._run_prescreen(db_session, "EURUSD"))[0] is True
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(
                    m15_now=[], recent_ana=[{"decision": "wait", "created_at": now - timedelta(minutes=10)}]
                )
            )
            assert (await runner._run_prescreen(db_session, "EURUSD"))[0] is True
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(
                    m15_now=[{"close": 1.1}],
                    ind_map={},
                    recent_ana=[{"decision": "wait", "created_at": now - timedelta(minutes=10)}],
                )
            )
            assert (await runner._run_prescreen(db_session, "EURUSD"))[0] is True

            # Open position present / old WAIT > 60m
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(
                    open_pos=[{"symbol": "EURUSD"}],
                    recent_ana=[{"decision": "wait", "created_at": now - timedelta(minutes=90)}],
                )
            )
            assert (await runner._run_prescreen(db_session, "EURUSD"))[0] is True
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(recent_ana=[{"decision": "wait", "created_at": now - timedelta(minutes=90)}])
            )
            assert (await runner._run_prescreen(db_session, "EURUSD"))[0] is True

            # VIX >= 35 skips EURUSD, ADX < 10 skips XAUUSD
            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_latest_vix=AsyncMock(return_value={"close": 38.0}),
                    get_economic_calendar=AsyncMock(return_value=[]),
                    get_news_items_window=AsyncMock(return_value=[]),
                )
            )
            ana_port_mod.register_analysis_data_port_factory(lambda _s: _PrePort())
            ok_vx, msg_vx = await runner._run_prescreen(db_session, "EURUSD")
            assert ok_vx is False and "VIX=38.0" in msg_vx

            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_latest_vix=AsyncMock(return_value={"close": 15.0}),
                    get_economic_calendar=AsyncMock(return_value=[]),
                    get_news_items_window=AsyncMock(return_value=[]),
                )
            )
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(ind_map={("D1", "ADX_14"): {"value_json": json.dumps({"adx": 7.5})}})
            )
            ok_adx, msg_adx = await runner._run_prescreen(db_session, "XAUUSD")
            assert ok_adx is False and "ADX=7.5" in msg_adx

            # Local gate bypass (>35%) + imminent calendar event < 15m -> skip
            mp.setattr(cu_mod, "get_symbol_currencies", lambda _s: ("EUR", "USD"))
            mp.setattr(
                pcal_mod,
                "compute_prescreen_skip_quality",
                AsyncMock(return_value={"local_heuristic": {"false_skip_rate_pct": 50.0}, "llm_prescreen": "not-dict"}),
            )
            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_latest_vix=AsyncMock(return_value={"close": 15.0}),
                    get_economic_calendar=AsyncMock(return_value=[{"event_name": "CPI"}]),
                    get_news_items_window=AsyncMock(return_value=[]),
                )
            )
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(ind_map={("D1", "ADX_14"): {"value_json": json.dumps({"adx": 25.0})}})
            )
            ok_cal, msg_cal = await runner._run_prescreen(db_session, "EURUSD")
            assert ok_cal is False and "High-impact event" in msg_cal

            # Local pre-check exception + calendar exception + _prescreen_client None
            mp.setattr(pcal_mod, "compute_prescreen_skip_quality", AsyncMock(side_effect=RuntimeError("cal err")))
            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(get_economic_calendar=AsyncMock(side_effect=RuntimeError("ec err")))
            )
            orig_h = runner._prescreen_client
            runner._prescreen_client = None
            assert (await runner._run_prescreen(db_session, "EURUSD")) == (True, "prescreen disabled - no client")
            runner._prescreen_client = orig_h

            # Risk state trading_paused + Saturday skip + llm_prescreen AttributeError (225-226)
            mp.setattr(pcal_mod, "compute_prescreen_skip_quality", AsyncMock(return_value=123))
            macro_port_mod.register_macro_data_port_factory(lambda _s: None)
            mp.setattr(te_mod.ToolExecutor, "execute", AsyncMock(side_effect=RuntimeError("te err")))
            assert (await runner._run_prescreen(db_session, "EURUSD")) == (True, "go")

            mp.setattr(
                pcal_mod,
                "compute_prescreen_skip_quality",
                AsyncMock(
                    return_value={
                        "local_heuristic": {"false_skip_rate_pct": 10.0},
                        "llm_prescreen": {"false_skip_rate_pct": 50.0},
                    }
                ),
            )
            mp.setattr(
                te_mod.ToolExecutor, "execute", AsyncMock(return_value={"trading_paused": True, "pause_reason": "dd"})
            )
            ok_p, msg_p = await runner._run_prescreen(db_session, "EURUSD")
            assert ok_p is False and "trading paused" in msg_p

            mp.setattr(te_mod.ToolExecutor, "execute", AsyncMock(side_effect=RuntimeError("te err")))
            clock.set_simulated_now(datetime(2026, 9, 5, 12, 0, tzinfo=timezone.utc))
            ok_wk, msg_wk = await runner._run_prescreen(db_session, "EURUSD")
            assert ok_wk is False and "Market closed" in msg_wk

            # Active BTCUSD: SR zones, swing points, breaking news (miss & hit), brief matrix direct & structured_json, override err, no budget attrs
            clock.set_simulated_now(now)
            p_sr = _PrePort(
                open_pos=[{"symbol": "BTCUSD"}],
                m15_now=[{"close": 1.1}],
                sr_zones=[{"price_high": 1.11, "price_low": 1.09, "strength": 4}],
                brief={
                    "confidence": 0.9,
                    "structured_json": json.dumps({"per_asset_macro_matrix": {"BTCUSD": {"tactical_catalyst": "ETF"}}}),
                },
            )
            ana_port_mod.register_analysis_data_port_factory(lambda _s: p_sr)
            runner._prescreen_client.classify_json = AsyncMock(return_value={"decision": "YES", "opportunity_score": 8})
            assert (await runner._run_prescreen(db_session, "BTCUSD")) == (True, "opportunity_score=8")

            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_latest_vix=AsyncMock(return_value=None),
                    get_economic_calendar=AsyncMock(return_value=[]),
                    get_news_items_window=AsyncMock(
                        return_value=[{"currency_tags": "EUR"}, {"currency_tags": "BTC,USD"}]
                    ),
                )
            )
            runner._prescreen_client.classify_json = AsyncMock(return_value={"decision": "NO", "reason": "skip"})
            assert (await runner._run_prescreen(db_session, "BTCUSD")) == (
                True,
                "forced_by_macro_override_breaking_news",
            )

            macro_port_mod.register_macro_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_latest_vix=AsyncMock(return_value=None),
                    get_economic_calendar=AsyncMock(return_value=[]),
                    get_news_items_window=AsyncMock(return_value=[{"currency_tags": "JPY"}]),
                )
            )
            p_mat = _PrePort(
                m15_now=[{"close": 1.1}],
                sr_zones=[],
                swings=[{"price": 1.09, "type": "swing_low"}],
                brief={"confidence": 0.9, "per_asset_macro_matrix": {"BTCUSD": {"tactical_catalyst": "Halving"}}},
            )
            ana_port_mod.register_analysis_data_port_factory(lambda _s: p_mat)
            assert (await runner._run_prescreen(db_session, "BTCUSD")) == (
                True,
                "forced_by_macro_override_tactical_catalyst",
            )

            # Unknown pair in NO override (336->360), valid structured_json w/o matching sym (370), override err, minimal client
            runner._prescreen_client.classify_json = AsyncMock(return_value={"decision": "NO", "reason": "unmapped"})
            assert (await runner._run_prescreen(db_session, "XYZ")) == (False, "unmapped")
            runner._prescreen_client.classify_json = AsyncMock(return_value={"decision": "NO", "reason": "skip"})
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(
                    brief={"confidence": 0.9, "structured_json": json.dumps({"per_asset_macro_matrix": {}})}
                )
            )
            assert (await runner._run_prescreen(db_session, "BTCUSD")) == (False, "skip")
            ana_port_mod.register_analysis_data_port_factory(lambda _s: _PrePort(raise_on={"brief", "sr"}))
            assert (await runner._run_prescreen(db_session, "BTCUSD")) == (False, "skip")
            runner._prescreen_client = SimpleNamespace(
                classify_json=AsyncMock(return_value={"decision": "NO", "reason": "min"})
            )
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: _PrePort(brief={"confidence": 0.9, "structured_json": "{bad"})
            )
            assert (await runner._run_prescreen(db_session, "BTCUSD")) == (False, "min")
            runner._prescreen_client.classify_json = AsyncMock(return_value={"decision": "MAYBE"})
            assert (await runner._run_prescreen(db_session, "BTCUSD")) == (False, "prescreen ambiguous - fail closed")
            runner._prescreen_client.classify_json = AsyncMock(side_effect=RuntimeError("llm err"))
            assert (await runner._run_prescreen(db_session, "BTCUSD"))[0] is False
            ana_port_mod.register_analysis_data_port_factory(lambda _s: None)
            runner._prescreen_client.classify_json = AsyncMock(return_value={"decision": "NO", "reason": "no port"})
            assert (await runner._run_prescreen(db_session, "BTCUSD")) == (False, "no port")
    finally:
        clock.reset_to_system_time()
        _restore_ports()


@pytest.mark.asyncio
async def test_runner_post_verifications_full(monkeypatch: pytest.MonkeyPatch, db_session: Any) -> None:
    now = datetime(2026, 9, 4, 14, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(now)
    try:
        runner = _make_runner({"trading": {"risk": {"max_open_risk_pct": 2.0}}})
        with monkeypatch.context() as mp:
            d0, c0 = await runner._post_process_analysis_verifications(
                db_session, "EURUSD", None, "wait", 0.5, {}, SimpleNamespace(), 7, {}, {}, {}
            )
            assert (d0, c0) == ("wait", 0.5)

            mp.setattr(rt_port_mod, "commit_session", AsyncMock())
            mp.setattr(utc_mod, "compute_unified_confluence_threshold", AsyncMock(return_value=(7, "ok")))

            # 1. entry_price invalid (59-60), adopted_bracket (75), OutputVerifier returns no decision + list entry_zone (94->97, 111->117),
            # missing_fields non-simulated compliance tracking (335-351), verification_ledger.get_passed_records (204..221), CONTRADICTS_OWN_FRAMEWORK, SecondOpinion disagree
            ana1 = SimpleNamespace(
                id=11,
                symbol="EURUSD",
                decision="buy",
                confidence=0.80,
                entry_price="bad-ep",
                lot_size=["bad-list"],
                stop_loss=1.09,
                take_profit=1.12,
                priced_in_score=None,
                confluence_score=None,
                execution_notes="",
                entry_zone=json.dumps({"adopted_bracket": {"entry": 1.1}}),
                specialist_biases_json=json.dumps({"biases": {"macro": "bullish"}}),
                reevaluation_trigger=json.dumps({"trigger": "ny_open"}),
                rationale="Initial",
            )
            mp.setattr(
                ov_mod.OutputVerifier,
                "verify_and_correct",
                AsyncMock(return_value=({"stop_loss": 1.09, "entry_price": 1.105}, ["sl_adj"])),
            )
            runner.mt5_client = None
            runner.verification_ledger = None
            runner.tool_executor = SimpleNamespace(
                verification_ledger=SimpleNamespace(
                    get_passed_records=lambda _s: [
                        SimpleNamespace(tool_name="other", details={}),
                        SimpleNamespace(tool_name="calculate_position_size", details={"recommended_lot_size": 0.2}),
                    ]
                )
            )
            mp.setattr(
                ihg_mod.InHarnessGroundingValidator, "verify_grounding", staticmethod(lambda **_kw: (True, [], {}))
            )
            mp.setattr(
                ctf_mod.CrossTimeframeConfirmationGate,
                "verify_htf_alignment",
                staticmethod(lambda **_kw: (True, "ok", {})),
            )
            mp.setattr(
                av_mod,
                "verify_adjudication",
                AsyncMock(
                    return_value={
                        "verdict": "CONTRADICTS_OWN_FRAMEWORK",
                        "mismatch_explanation": "bad",
                        "deterministic_fallback": True,
                    }
                ),
            )

            clock.reset_to_system_time()
            comp_saved: list[tuple[str, str]] = []
            pv_port = SimpleNamespace(
                get_system_config=AsyncMock(
                    side_effect=lambda k: (
                        "{bad"
                        if "compliance" in k
                        else (
                            json.dumps({"flagged_at": (clock.now() - timedelta(hours=2)).isoformat()})
                            if "disagreement" in k
                            else None
                        )
                    )
                ),
                set_system_config=AsyncMock(side_effect=lambda k, v: comp_saved.append((k, v))),
                delete_system_config=AsyncMock(),
                get_paper_trades=AsyncMock(return_value=[{"exit_reason": "sl_hit"}, {"exit_reason": "sl_hit"}]),
            )
            ana_port_mod.register_analysis_data_port_factory(lambda _s: pv_port)
            mp.setattr(
                runner,
                "_run_second_opinion_check",
                AsyncMock(return_value={"agree": False, "disagreement_category": "bias", "reason": "weak"}),
            )

            d1, c1 = await runner._post_process_analysis_verifications(
                db_session,
                "EURUSD",
                ana1,
                "buy",
                0.80,
                {
                    "precomputed_invariants": {"dealing_range_pos": "bad", "liquidity_sweep_detected": True},
                    "regime_classification": "TREND",
                },
                SimpleNamespace(),
                7,
                {},
                {},
                {},
            )
            assert d1 == "buy" and c1 == pytest.approx(0.80 * 0.80 * 0.92) and comp_saved

            # 2. OutputVerifier verified=None (85->117), mt5 sync + equity/margin, ez lot_size (223),
            # ground soft warning without keyword (244->274), ground reject with keyword (254-262),
            # HTF reject + bundle dealing_range_pos invalid (289-293, 309-314), CONFIRM/FLAG_FOR_REVIEW (440, 444),
            # UNVERIFIED on buy (455), naive timestamp disagreement flag + SecondOpinion agree w/ SL streak (523-528)
            clock.set_simulated_now(now)
            runner.mt5_client = SimpleNamespace(get_account_info=AsyncMock(return_value={"equity": 0}))
            runner.tool_executor = None
            ana2 = SimpleNamespace(
                id=12,
                symbol="EURUSD",
                decision="buy",
                confidence=0.80,
                entry_price=None,
                lot_size="abc",
                stop_loss=1.09,
                take_profit=1.12,
                priced_in_score=5,
                confluence_score=None,
                execution_notes="",
                entry_zone="{}",
                specialist_biases_json=None,
                reevaluation_trigger={"trigger_condition": "retest OB"},
                rationale="Base",
            )
            mp.setattr(ov_mod.OutputVerifier, "verify_and_correct", AsyncMock(return_value=(None, [])))
            mp.setattr(
                ihg_mod.InHarnessGroundingValidator,
                "verify_grounding",
                staticmethod(lambda **_kw: (False, ["soft warning"], {})),
            )
            pv_port2 = SimpleNamespace(
                get_system_config=AsyncMock(
                    side_effect=lambda k: (
                        json.dumps({"computed_at": "bad-dt", "biases": {"macro": "bullish"}})
                        if "pending_specialist" in k
                        else (now - timedelta(minutes=5)).replace(tzinfo=None).isoformat()
                    )
                ),
                set_system_config=AsyncMock(),
                delete_system_config=AsyncMock(),
            )
            ana_port_mod.register_analysis_data_port_factory(lambda _s: pv_port2)
            mp.setattr(
                av_mod,
                "verify_adjudication",
                AsyncMock(return_value={"verdict": "UNVERIFIED", "mismatch_explanation": "down"}),
            )
            mp.setattr(runner, "_get_symbol_sl_streak", AsyncMock(return_value=2))
            mp.setattr(runner, "_run_second_opinion_check", AsyncMock(return_value={"agree": True}))
            d2, _ = await runner._post_process_analysis_verifications(
                db_session,
                "EURUSD",
                ana2,
                "buy",
                0.80,
                {"dealing_range_pos": "bad"},
                SimpleNamespace(),
                7,
                {},
                {},
                {},
            )
            assert d2 == "buy" and "SL beruntun" in ana2.rationale

            # 2b. Full verified fields (89, 91, 93, 95-96), sync get_account_info (172, 176-177), ez lot_size (223), CONFIRM non-conditional (440)
            ana2b = SimpleNamespace(
                id=120,
                symbol="EURUSD",
                decision="buy",
                confidence=0.80,
                entry_price=None,
                lot_size=None,
                stop_loss=1.09,
                take_profit=1.12,
                priced_in_score=5,
                confluence_score=8,
                execution_notes="",
                entry_zone=json.dumps({"lot_size": 0.25}),
                specialist_biases_json=json.dumps({"biases": {"macro": "bullish"}}),
                reevaluation_trigger="{}",
                rationale="Base",
            )
            runner.mt5_client = SimpleNamespace(get_account_info=lambda: {"equity": 10000.0, "margin_free": 5000.0})
            mp.setattr(
                ov_mod.OutputVerifier,
                "verify_and_correct",
                AsyncMock(
                    return_value=(
                        {
                            "stop_loss": 1.09,
                            "take_profit": 1.13,
                            "confluence_score": 9,
                            "priced_in_score": 4,
                            "decision": "buy",
                        },
                        [],
                    )
                ),
            )
            mp.setattr(
                ihg_mod.InHarnessGroundingValidator,
                "verify_grounding",
                staticmethod(lambda **_kw: (False, ["too tight SL"], {})),
            )
            mp.setattr(
                av_mod,
                "verify_adjudication",
                AsyncMock(return_value={"verdict": "CONFIRM", "is_conditional_wait": False}),
            )
            runner._get_symbol_sl_streak = AsyncMock(return_value=0)
            assert (
                await runner._post_process_analysis_verifications(
                    db_session, "EURUSD", ana2b, "buy", 0.80, {}, SimpleNamespace(), 7, {}, {}, {}
                )
            )[0] == "wait"

            # 2c. HTF reject (309-314) + FLAG_FOR_REVIEW (444) + compliance port None/fresh (340->345, 348->353)
            clock.reset_to_system_time()
            ana2c = SimpleNamespace(
                **{
                    **ana2b.__dict__,
                    "decision": "buy",
                    "confluence_score": 9,
                    "priced_in_score": None,
                    "entry_zone": "{}",
                }
            )
            runner.mt5_client = SimpleNamespace(get_account_info=lambda: [])
            mp.setattr(ov_mod.OutputVerifier, "verify_and_correct", AsyncMock(return_value=(None, [])))
            mp.setattr(
                ihg_mod.InHarnessGroundingValidator, "verify_grounding", staticmethod(lambda **_kw: (True, [], {}))
            )
            mp.setattr(
                ctf_mod.CrossTimeframeConfirmationGate,
                "verify_htf_alignment",
                staticmethod(lambda **_kw: (False, "HTF counter", {})),
            )
            mp.setattr(
                av_mod,
                "verify_adjudication",
                AsyncMock(return_value={"verdict": "FLAG_FOR_REVIEW", "mismatch_explanation": "minor"}),
            )
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_system_config=AsyncMock(return_value=None), set_system_config=AsyncMock()
                )
            )
            assert (
                await runner._post_process_analysis_verifications(
                    db_session,
                    "EURUSD",
                    ana2c,
                    "buy",
                    0.80,
                    {"dealing_range_pos": "0.5"},
                    SimpleNamespace(),
                    7,
                    {"macro": "bullish"},
                    {},
                    {},
                )
            )[0] == "wait"
            ana_port_mod.register_analysis_data_port_factory(lambda _s: None)
            await runner._post_process_analysis_verifications(
                db_session,
                "EURUSD",
                SimpleNamespace(
                    **{
                        **ana2b.__dict__,
                        "decision": "buy",
                        "confluence_score": None,
                        "priced_in_score": 5,
                        "reevaluation_trigger": None,
                    }
                ),
                "buy",
                0.80,
                {},
                SimpleNamespace(),
                7,
                {"macro": "bullish"},
                {},
                {},
            )
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_system_config=AsyncMock(return_value=None),
                    set_system_config=AsyncMock(side_effect=RuntimeError("save err")),
                )
            )
            await runner._post_process_analysis_verifications(
                db_session,
                "EURUSD",
                SimpleNamespace(
                    **{**ana2b.__dict__, "decision": "buy", "confluence_score": None, "priced_in_score": 5}
                ),
                "buy",
                0.80,
                {},
                SimpleNamespace(),
                7,
                {},
                {},
                {},
            )
            clock.set_simulated_now(now)
            mp.setattr(
                ctf_mod.CrossTimeframeConfirmationGate,
                "verify_htf_alignment",
                staticmethod(lambda **_kw: (True, "ok", {})),
            )
            mp.setattr(runner, "_get_symbol_sl_streak", AsyncMock(return_value=2))

            # 3. OutputVerifier wait -> TradeTrajectoryLogger (124-142, both ok and err!), list/bad JSON entry_zone (114-115), CONFIRM conditional wait (436), pending w/o computed_at (381->390)
            ana3 = SimpleNamespace(
                id=13,
                symbol="EURUSD",
                decision="buy",
                confidence=0.80,
                entry_price=None,
                stop_loss=1.09,
                take_profit=1.12,
                priced_in_score=7,
                confluence_score=7,
                execution_notes="",
                entry_zone="{}",
                specialist_biases_json="{bad",
                reevaluation_trigger=json.dumps({"trigger": "wait until NY open"}),
                rationale="R3",
            )
            mp.setattr(ttl_mod.TradeTrajectoryLogger, "log_trajectory", lambda _s, **_kw: None)
            mp.setattr(
                ov_mod.OutputVerifier,
                "verify_and_correct",
                AsyncMock(return_value=({"decision": "wait", "entry_price": 1.1}, [])),
            )
            mp.setattr(
                av_mod,
                "verify_adjudication",
                AsyncMock(return_value={"verdict": "CONFIRM", "is_conditional_wait": True}),
            )
            pv_port3 = SimpleNamespace(
                get_system_config=AsyncMock(return_value=json.dumps({"biases": {"macro": "bullish"}}))
            )
            ana_port_mod.register_analysis_data_port_factory(lambda _s: pv_port3)
            d3, _ = await runner._post_process_analysis_verifications(
                db_session, "EURUSD", ana3, "buy", 0.80, {}, SimpleNamespace(), 7, {}, {}, {}
            )
            assert d3 == "wait"

            # Entry_zone list (111->117) + "{bad" on verified_entry (114-115) + TradeTrajectoryLogger raises (141-142) + CONTRADICTS when wait (431->433) + pending get_system_config raises (394-395) + raw reevaluation_trigger (406-407)
            ana3b = SimpleNamespace(
                **{
                    **ana3.__dict__,
                    "decision": "buy",
                    "entry_zone": json.dumps(["not-dict"]),
                    "reevaluation_trigger": json.dumps({"t": 1}),
                }
            )
            mp.setattr(
                ttl_mod.TradeTrajectoryLogger,
                "log_trajectory",
                lambda _s, **_kw: (_ for _ in ()).throw(RuntimeError("ttl err")),
            )
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(get_system_config=AsyncMock(side_effect=RuntimeError("cfg err")))
            )
            mp.setattr(
                av_mod,
                "verify_adjudication",
                AsyncMock(return_value={"verdict": "CONTRADICTS_OWN_FRAMEWORK", "mismatch_explanation": "x"}),
            )
            mp.setattr(
                ihg_mod.InHarnessGroundingValidator,
                "verify_grounding",
                staticmethod(lambda **_kw: (_ for _ in ()).throw(RuntimeError("grd err"))),
            )
            await runner._post_process_analysis_verifications(
                db_session, "EURUSD", ana3b, "wait", 0.80, {}, SimpleNamespace(), 7, {"macro": "bullish"}, {}, {}
            )
            ana3b_bad = SimpleNamespace(**{**ana3.__dict__, "decision": "buy", "entry_zone": "{bad"})
            await runner._post_process_analysis_verifications(
                db_session, "EURUSD", ana3b_bad, "wait", 0.80, {}, SimpleNamespace(), 7, {}, {}, {}
            )

            class _FlipEntryZoneAna:
                id = 139
                symbol = "EURUSD"
                decision = "buy"
                confidence = 0.80
                entry_price = None
                stop_loss = 1.09
                take_profit = 1.12
                priced_in_score = 7
                confluence_score = 7
                execution_notes = ""
                specialist_biases_json = None
                reevaluation_trigger = "{}"
                rationale = "R"
                _reads = 0

                @property
                def entry_zone(self) -> str:
                    self._reads += 1
                    return "{}" if self._reads <= 2 else "{bad"

            await runner._post_process_analysis_verifications(
                db_session, "EURUSD", _FlipEntryZoneAna(), "wait", 0.80, {}, SimpleNamespace(), 7, {}, {}, {}
            )
            await runner._post_process_analysis_verifications(
                db_session,
                "EURUSD",
                SimpleNamespace(**{**ana3.__dict__, "decision": "wait", "reevaluation_trigger": "plain text"}),
                "wait",
                0.80,
                {},
                SimpleNamespace(),
                7,
                {"macro": "bullish"},
                {},
                {},
            )
            ana3c = SimpleNamespace(**{**ana3.__dict__, "decision": "buy"})
            mp.setattr(ov_mod.OutputVerifier, "verify_and_correct", AsyncMock(side_effect=RuntimeError("ov err")))
            assert (
                await runner._post_process_analysis_verifications(
                    db_session, "EURUSD", ana3c, "buy", 0.80, {}, SimpleNamespace(), 7, {}, {}, {}
                )
            )[0] == "wait"
            # OutputVerifier passes decision='buy' then Grounding throws (268-271) + pending fresh aware ISO (384->386->390) + adj OTHER & RuntimeError (447->460, 457-458) + empty lot_size in v_ledger
            runner.mt5_client = SimpleNamespace(get_account_info=AsyncMock(side_effect=RuntimeError("mt5 err")))
            runner.verification_ledger = SimpleNamespace(
                get_passed_records=lambda _s: [
                    SimpleNamespace(tool_name="other", details={}),
                    SimpleNamespace(tool_name="calculate_position_size", details={}),
                ]
            )
            ana4 = SimpleNamespace(
                **{
                    **ana3.__dict__,
                    "decision": "buy",
                    "confluence_score": 10,
                    "priced_in_score": 2,
                    "entry_zone": "{}",
                    "specialist_biases_json": None,
                }
            )
            mp.setattr(ov_mod.OutputVerifier, "verify_and_correct", AsyncMock(return_value=({"decision": "buy"}, [])))
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_system_config=AsyncMock(
                        side_effect=lambda k: (
                            json.dumps(
                                {
                                    "computed_at": (now - timedelta(minutes=2)).isoformat(),
                                    "biases": {"macro": "bullish"},
                                }
                            )
                            if "pending_specialist" in k
                            else None
                        )
                    )
                )
            )
            mp.setattr(runner, "_get_symbol_sl_streak", AsyncMock(return_value=0))
            mp.setattr(
                av_mod, "verify_adjudication", AsyncMock(side_effect=[{"verdict": "OTHER"}, RuntimeError("adj err")])
            )
            d4, _ = await runner._post_process_analysis_verifications(
                db_session, "EURUSD", ana4, "buy", 0.80, {}, SimpleNamespace(), 7, {}, {}, {}
            )
            assert d4 == "wait"
            # Stale naive ISO pending_specialist_biases (385, 387, 390->397) + verify_adjudication RuntimeError (457-458)
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_system_config=AsyncMock(
                        side_effect=lambda k: (
                            json.dumps(
                                {
                                    "computed_at": (now - timedelta(hours=1)).replace(tzinfo=None).isoformat(),
                                    "biases": {"macro": "bullish"},
                                }
                            )
                            if "pending_specialist" in k
                            else None
                        )
                    )
                )
            )
            await runner._post_process_analysis_verifications(
                db_session,
                "EURUSD",
                SimpleNamespace(**{**ana4.__dict__, "decision": "wait"}),
                "wait",
                0.80,
                {},
                SimpleNamespace(),
                7,
                {},
                {},
                {},
            )
            await runner._post_process_analysis_verifications(
                db_session,
                "EURUSD",
                SimpleNamespace(**{**ana4.__dict__, "decision": "wait"}),
                "wait",
                0.80,
                {},
                SimpleNamespace(),
                7,
                {"macro": "bullish"},
                {},
                {},
            )
            runner.verification_ledger = None

            # threshold failure on active buy (471-475), expired disagreement while simulated (501->510), UNVERIFIED on wait (454->456), high confluence skip second opinion (512->530), lot_size preset (202->222)
            ana5 = SimpleNamespace(
                **{**ana4.__dict__, "decision": "buy", "lot_size": 0.15, "confluence_score": 20, "priced_in_score": 2}
            )
            mp.setattr(
                ihg_mod.InHarnessGroundingValidator, "verify_grounding", staticmethod(lambda **_kw: (True, [], {}))
            )
            mp.setattr(utc_mod, "compute_unified_confluence_threshold", AsyncMock(side_effect=RuntimeError("thr err")))
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(get_system_config=AsyncMock(return_value=None))
            )
            d5, _ = await runner._post_process_analysis_verifications(
                db_session, "EURUSD", ana5, "buy", 0.80, {}, SimpleNamespace(), 7, {}, {}, {}
            )
            assert d5 == "buy"
            await runner._post_process_analysis_verifications(
                db_session,
                "EURUSD",
                SimpleNamespace(**{**ana4.__dict__, "decision": "buy", "confluence_score": 10, "priced_in_score": 2}),
                "buy",
                0.80,
                {},
                SimpleNamespace(),
                7,
                {},
                {},
                {},
            )

            # Unparseable flag_data triggers 504 + bad ISO triggers 505-506 + error triggers 507-508 + expired flagged_at (501->510)
            ana6 = SimpleNamespace(**{**ana4.__dict__, "decision": "buy", "confluence_score": 10, "priced_in_score": 2})
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(get_system_config=AsyncMock(return_value="{}"))
            )
            assert (
                await runner._post_process_analysis_verifications(
                    db_session, "EURUSD", ana6, "buy", 0.80, {}, SimpleNamespace(), 7, {}, {}, {}
                )
            )[0] == "buy"
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_system_config=AsyncMock(
                        return_value=json.dumps({"flagged_at": (now - timedelta(hours=1)).isoformat()})
                    )
                )
            )
            await runner._post_process_analysis_verifications(
                db_session,
                "EURUSD",
                SimpleNamespace(**{**ana4.__dict__, "decision": "buy", "confluence_score": 10, "priced_in_score": 2}),
                "buy",
                0.80,
                {},
                SimpleNamespace(),
                7,
                {},
                {},
                {},
            )
            mp.setattr(
                av_mod,
                "verify_adjudication",
                AsyncMock(return_value={"verdict": "UNVERIFIED", "mismatch_explanation": "x"}),
            )
            await runner._post_process_analysis_verifications(
                db_session,
                "EURUSD",
                SimpleNamespace(**{**ana4.__dict__, "decision": "wait"}),
                "wait",
                0.80,
                {},
                SimpleNamespace(),
                7,
                {"macro": "bullish"},
                {},
                {},
            )
            mp.setattr(
                ctf_mod.CrossTimeframeConfirmationGate,
                "verify_htf_alignment",
                staticmethod(lambda **_kw: (_ for _ in ()).throw(RuntimeError("htf err"))),
            )
            assert (
                await runner._post_process_analysis_verifications(
                    db_session,
                    "EURUSD",
                    SimpleNamespace(**{**ana4.__dict__, "decision": "buy"}),
                    "buy",
                    0.80,
                    {},
                    SimpleNamespace(),
                    7,
                    {},
                    {},
                    {},
                )
            )[0] == "wait"

            ana7 = SimpleNamespace(**{**ana4.__dict__, "decision": "buy", "confluence_score": 10, "priced_in_score": 2})
            mp.setattr(
                ctf_mod.CrossTimeframeConfirmationGate,
                "verify_htf_alignment",
                staticmethod(lambda **_kw: (True, "ok", {})),
            )
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(get_system_config=AsyncMock(return_value="bad-iso"))
            )
            await runner._post_process_analysis_verifications(
                db_session, "EURUSD", ana7, "buy", 0.80, {}, SimpleNamespace(), 7, {}, {}, {}
            )
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(get_system_config=AsyncMock(side_effect=RuntimeError("cfg")))
            )
            await runner._post_process_analysis_verifications(
                db_session, "EURUSD", ana7, "buy", 0.80, {}, SimpleNamespace(), 7, {}, {}, {}
            )

            # Non buy/sell/wait skips adjudication (353->460)
            ana8 = SimpleNamespace(**{**ana4.__dict__, "decision": "avoid"})
            await runner._post_process_analysis_verifications(
                db_session, "EURUSD", ana8, "wait", 0.5, {}, SimpleNamespace(), 7, {}, {}, {}
            )
    finally:
        clock.reset_to_system_time()
        _restore_ports()


@pytest.mark.asyncio
async def test_runner_single_asset_helpers_and_run_one_full(monkeypatch: pytest.MonkeyPatch, db_session: Any) -> None:
    now = datetime(2026, 9, 4, 14, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(now)
    try:
        runner = _make_runner(
            {
                "trading": {"symbols": ["EURUSD"], "always_open_assets": ["BTCUSD"], "cost_mode": "lite"},
                "analysis": {"debate": {"enabled": True}},
                "llm": {"task_roles": {"stage2_per_asset_primary": {"billing_fallback": "fb-m"}}},
            }
        )
        with monkeypatch.context() as mp:
            # 1. single_asset_helpers direct calls (including line 27+28 of _get_create_client)
            assert callable(sah_mod._get_create_client())
            with monkeypatch.context() as mp_rc:
                mp_rc.delattr(runner_mod, "create_client", raising=False)
                assert callable(sah_mod._get_create_client())

            mp.setattr(
                inv_mod, "compute_trade_invariants", lambda **_kw: {"bracket_options": "BR", "dealing_range_pos": 0.5}
            )
            mp.setattr(inv_mod, "format_invariants_for_prompt", lambda _d: "INV_STR")
            mp.setattr(
                ilo_mod,
                "compute_optimal_levels",
                AsyncMock(
                    side_effect=[
                        {"entry_allowed": True},
                        {"entry_allowed": True},
                        {"entry_allowed": False},
                        {"entry_allowed": False},
                        RuntimeError("opt fail"),
                    ]
                ),
            )

            inv_blocks: list[tuple[str, str]] = []
            raw_b: dict[str, Any] = {
                "get_price_history_H4": {"bars": [{"close": 1.08}, {"close": 1.09}, {"close": 1.10}]},
                "get_atr_H4": {"atr": 0.01},
                "daily_range_context": {"adr_5d": 0.02},
                "get_smc_zones_H4": {"zones": [{"z": 1}], "sr_zones": [{"sr": 1}]},
                "get_fibonacci_levels_H4": [{"lvl": 1}],
                "regime_classification": {"EURUSD": "TRENDING"},
            }
            cur_px, atr_f, adr_f = await sah_mod.compute_prompt_invariants(
                runner.settings, "EURUSD", raw_b, inv_blocks, session=db_session
            )
            assert cur_px == 1.10 and atr_f == 0.01 and adr_f == 0.02 and inv_blocks
            assert await sah_mod.compute_prompt_invariants(runner.settings, "EURUSD", "not-dict", []) == (
                None,
                None,
                None,
            )

            raw_b2: dict[str, Any] = {
                "get_technical_indicators_H4": {"current_close": 1.12},
                "get_atr_H4": 0.01,
                "get_smc_zones_H4": [{"z": 2}],
                "get_fibonacci_levels_H4": {"levels": [{"lvl": 2}]},
                "regime_classification": "RANGING",
            }
            await sah_mod.compute_prompt_invariants(runner.settings, "EURUSD", raw_b2, [], session=db_session)
            await sah_mod.compute_prompt_invariants(runner.settings, "EURUSD", raw_b2, [], session=None)
            await sah_mod.compute_prompt_invariants(
                runner.settings,
                "EURUSD",
                {"get_price_history_H4": {"bars": [{"close": 1.11}]}, "get_atr_H4": 0.01},
                [],
                session=db_session,
            )
            mp.setattr(
                inv_mod, "compute_trade_invariants", lambda **_kw: (_ for _ in ()).throw(RuntimeError("inv boom"))
            )
            assert await sah_mod.compute_prompt_invariants(
                runner.settings, "EURUSD", raw_b2, [], session=db_session
            ) == (1.12, 0.01, None)

            # handle_billing_fallback (8 args, returns dict)
            act_cli = SimpleNamespace(max_tool_turns=5)
            r_nobill = {"is_billing_error": False}
            assert (
                await sah_mod.handle_billing_fallback(runner, db_session, "EURUSD", r_nobill, act_cli, "s", "u", [])
                is r_nobill
            )
            runner.is_fallback_always_approved = lambda: False
            runner.consent_callback = None
            r_bill = {"is_billing_error": True}
            assert (
                await sah_mod.handle_billing_fallback(runner, db_session, "EURUSD", r_bill, act_cli, "s", "u", [])
                is r_bill
            )
            runner.consent_callback = AsyncMock(return_value=False)
            assert (
                await sah_mod.handle_billing_fallback(runner, db_session, "EURUSD", r_bill, act_cli, "s", "u", [])
                is r_bill
            )

            fb_cli = SimpleNamespace(
                run_agent_from_messages=AsyncMock(
                    side_effect=[
                        {"success": True, "decision": "wait"},
                        {"success": True, "decision": "wait"},
                        {"success": False},
                    ]
                )
            )
            mp.setattr(sah_mod, "_get_create_client", lambda: lambda *_a, **_kw: fb_cli)
            mp.setattr(pc_mod.PromptCompiler, "compile_role_system_prompt", lambda p, **_kw: p)
            runner.consent_callback = AsyncMock(return_value=True)
            assert (await sah_mod.handle_billing_fallback(runner, db_session, "EURUSD", r_bill, act_cli, "s", "u", []))[
                "success"
            ] is True
            # is_fallback_always_approved toggles True->False while consent_callback=None (172->178)
            runner.consent_callback = None
            toggle = iter([True, False])
            runner.is_fallback_always_approved = lambda: next(toggle)
            assert (
                await sah_mod.handle_billing_fallback(runner, db_session, "EURUSD", r_bill, act_cli, "s", "u", [])
                is r_bill
            )
            runner.is_fallback_always_approved = lambda: True
            assert (await sah_mod.handle_billing_fallback(runner, db_session, "EURUSD", r_bill, act_cli, "s", "u", []))[
                "success"
            ] is True
            r_bill_ctx = {"is_billing_error": True, "context_messages": [{"role": "user", "content": "hi"}]}
            assert (
                await sah_mod.handle_billing_fallback(runner, db_session, "EURUSD", r_bill_ctx, act_cli, "s", "u", [])
                is r_bill_ctx
            )

            # extract_entry_price_from_analysis
            assert sah_mod.extract_entry_price_from_analysis(SimpleNamespace(entry_zone={"price": 1.12})) == 1.12
            assert (
                sah_mod.extract_entry_price_from_analysis(SimpleNamespace(entry_zone={"low": 1.10}, entry_price=1.11))
                == 1.11
            )
            assert (
                sah_mod.extract_entry_price_from_analysis(SimpleNamespace(entry_zone="{bad", entry_price="1.09"))
                == 1.09
            )
            assert (
                sah_mod.extract_entry_price_from_analysis(SimpleNamespace(entry_zone=None, entry_price="bad")) is None
            )
            assert (
                sah_mod.extract_entry_price_from_analysis(SimpleNamespace(entry_zone=None, price_at_analysis="1.08"))
                == 1.08
            )
            assert (
                sah_mod.extract_entry_price_from_analysis(SimpleNamespace(entry_zone=None, price_at_analysis="bad"))
                is None
            )
            assert (
                sah_mod.extract_entry_price_from_analysis(SimpleNamespace(entry_zone=None, current_price="1.07"))
                == 1.07
            )
            assert (
                sah_mod.extract_entry_price_from_analysis(SimpleNamespace(entry_zone=None, current_price="bad")) is None
            )

            # evaluate_debate_candidate_and_levels + invalidation recovery (below & above) + bracket generation + read-only analysis
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_ohlcv_bars=AsyncMock(return_value=[{"close": 1.10}]),
                    get_latest_indicator=AsyncMock(side_effect=[None, {"value_json": json.dumps({"atr": 0.01})}]),
                )
            )
            brackets = {
                "long_option_a": {"stop_loss": 1.09, "take_profit": 1.12},
                "short_option_b": {"stop_loss": 1.12, "take_profit": 1.09},
            }
            mp.setattr(inv_mod, "generate_concrete_bracket_options", lambda **_kw: brackets)
            ana_inval_b = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss=None,
                take_profit=None,
                invalidation_price=1.088,
                invalidation_direction="below",
                specialist_adjudication={"conflict_detected": True},
                rationale="bullish",
            )
            ev_ib = await sah_mod.evaluate_debate_candidate_and_levels(
                ana_inval_b, db_session, "EURUSD", 1.10, {}, None, {"regime_classification": {"EURUSD": "TRENDING"}}
            )
            assert ev_ib[0] is True and ev_ib[1] == 1.088

            # Invalid partial sl/tp below & above (with db_session + ATR) + too-far invalidation generating brackets + None brackets fallback
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_ohlcv_bars=AsyncMock(return_value=[{"close": 1.10}]),
                    get_latest_indicator=AsyncMock(return_value={"value_json": json.dumps({"atr": 0.01})}),
                )
            )
            ana_b_sl = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss=1.09,
                take_profit=None,
                invalidation_price=1.088,
                invalidation_direction="below",
                specialist_adjudication={"conflict_detected": True},
                rationale="bullish",
            )
            await sah_mod.evaluate_debate_candidate_and_levels(ana_b_sl, db_session, "EURUSD", 1.10, {}, brackets, {})
            ana_b_tp = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss=None,
                take_profit=1.12,
                invalidation_price=1.088,
                invalidation_direction="below",
                specialist_adjudication={"conflict_detected": True},
                rationale="bullish",
            )
            await sah_mod.evaluate_debate_candidate_and_levels(ana_b_tp, db_session, "EURUSD", 1.10, {}, brackets, {})
            ana_a_sl = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss=1.11,
                take_profit=None,
                invalidation_price=1.112,
                invalidation_direction="above",
                specialist_adjudication={"conflict_detected": True},
                rationale="bearish",
            )
            await sah_mod.evaluate_debate_candidate_and_levels(ana_a_sl, db_session, "EURUSD", 1.10, {}, brackets, {})
            ana_a_tp = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss=None,
                take_profit=1.08,
                invalidation_price=1.112,
                invalidation_direction="above",
                specialist_adjudication={"conflict_detected": True},
                rationale="bearish",
            )
            await sah_mod.evaluate_debate_candidate_and_levels(ana_a_tp, db_session, "EURUSD", 1.10, {}, brackets, {})
            mp.setattr(
                inv_mod,
                "generate_concrete_bracket_options",
                lambda **_kw: (_ for _ in ()).throw(RuntimeError("br1")) if getattr(inv_mod, "_c", 0) == 0 else None,
            )
            _br_seq = iter([RuntimeError("br1"), brackets, None, None])

            def _br_step(**_kw: Any) -> Any:
                nxt = next(_br_seq)
                if isinstance(nxt, BaseException):
                    raise nxt
                return nxt

            mp.setattr(inv_mod, "generate_concrete_bracket_options", _br_step)
            ana_far = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss=1.09,
                take_profit=None,
                invalidation_price=1.01,
                invalidation_direction="below",
                specialist_adjudication={"conflict_detected": True},
                rationale="bullish",
            )
            await sah_mod.evaluate_debate_candidate_and_levels(ana_far, db_session, "EURUSD", 1.10, None, None, None)
            ana_nbr = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss=None,
                take_profit=None,
                specialist_adjudication={"conflict_detected": True},
                rationale="bullish",
            )
            await sah_mod.evaluate_debate_candidate_and_levels(ana_nbr, db_session, "EURUSD", 1.10, None, None, {})
            mp.setattr(inv_mod, "generate_concrete_bracket_options", lambda **_kw: brackets)
            ana_bull_tp = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss=None,
                take_profit=1.12,
                specialist_adjudication={"conflict_detected": True},
                rationale="bullish",
            )
            await sah_mod.evaluate_debate_candidate_and_levels(
                ana_bull_tp, db_session, "EURUSD", 1.10, {"technical": "bullish"}, brackets, {}
            )
            ana_sess_none = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss=None,
                take_profit=None,
                specialist_adjudication={"conflict_detected": True},
                rationale="bullish",
            )
            await sah_mod.evaluate_debate_candidate_and_levels(ana_sess_none, None, "EURUSD", 1.10, {}, brackets, {})
            ana_set = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss=1.09,
                take_profit=1.12,
                specialist_adjudication={"conflict_detected": True},
                rationale="bullish",
            )
            await sah_mod.evaluate_debate_candidate_and_levels(
                ana_set, db_session, "EURUSD", 1.10, {"technical": "bullish"}, brackets, {}
            )

            ana_inval_a = SimpleNamespace(
                decision="wait",
                confluence_score=8,
                priced_in_score=4,
                stop_loss="bad",
                take_profit=None,
                invalidation_price=1.112,
                invalidation_direction="above",
                specialist_adjudication={"conflict_detected": True},
                rationale="bearish",
            )
            ev_ia = await sah_mod.evaluate_debate_candidate_and_levels(
                ana_inval_a, db_session, "EURUSD", 1.10, {}, brackets, {}
            )
            assert ev_ia[0] is True and ev_ia[1] == 1.112

            # Exhaustion/priced-in skip (350) + empty OHLCV/corrupt ATR (298-299) + analysis None with brackets (335->341)
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_ohlcv_bars=AsyncMock(return_value=[]),
                    get_latest_indicator=AsyncMock(return_value={"value_json": "{bad"}),
                )
            )
            assert (
                await sah_mod.evaluate_debate_candidate_and_levels(
                    SimpleNamespace(
                        decision="wait", confluence_score=8, priced_in_score=9, stop_loss="bad", take_profit=None
                    ),
                    db_session,
                    "EURUSD",
                    None,
                    None,
                    None,
                    None,
                )
            )[0] is False
            assert (
                await sah_mod.evaluate_debate_candidate_and_levels(None, db_session, "EURUSD", 1.10, None, brackets, {})
            )[0] is False

            # Auto generate brackets inside block + read-only analysis + commit error
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_ohlcv_bars=AsyncMock(return_value=[{"close": 1.10}]),
                    get_latest_indicator=AsyncMock(side_effect=[{"value_json": "0.01"}, {"value_json": "0.01"}]),
                )
            )

            class _ReadOnlyAna:
                decision = "wait"
                confluence_score = 8
                priced_in_score = 4
                specialist_adjudication = {"conflict_detected": True}
                rationale = "bearish setup"

                @property
                def stop_loss(self) -> None:
                    return None

                @stop_loss.setter
                def stop_loss(self, _v: Any) -> None:
                    raise RuntimeError("ro sl")

                @property
                def take_profit(self) -> None:
                    return None

                @take_profit.setter
                def take_profit(self, _v: Any) -> None:
                    raise RuntimeError("ro tp")

                def __setattr__(self, name: str, val: Any) -> None:
                    if name == "bracket_options":
                        raise RuntimeError("ro brackets")
                    super().__setattr__(name, val)

            await sah_mod.evaluate_debate_candidate_and_levels(
                _ReadOnlyAna(), db_session, "EURUSD", 1.10, {"technical": "bearish", "macro": "neutral"}, None, None
            )

            # Data port None + wait low conf + sync error + bracket generation exception + None analysis
            ana_port_mod.register_analysis_data_port_factory(lambda _s: None)
            await sah_mod.evaluate_debate_candidate_and_levels(
                SimpleNamespace(decision="wait", confluence_score=5, priced_in_score=4, exhaustion_score=4),
                db_session,
                "EURUSD",
                1.10,
                {},
                brackets,
                {},
            )
            mp.setattr(
                inv_mod,
                "generate_concrete_bracket_options",
                lambda **_kw: (_ for _ in ()).throw(RuntimeError("br fail")),
            )
            await sah_mod.evaluate_debate_candidate_and_levels(
                SimpleNamespace(
                    decision="wait",
                    confluence_score=8,
                    priced_in_score=4,
                    stop_loss=None,
                    take_profit=None,
                    specialist_adjudication={"conflict_detected": True},
                    rationale="bullish",
                ),
                db_session,
                "EURUSD",
                1.10,
                {"technical": "bullish"},
                None,
                {},
            )
            await sah_mod.evaluate_debate_candidate_and_levels(
                SimpleNamespace(decision="buy", confluence_score="bad", priced_in_score=4, rationale="ok"),
                db_session,
                "EURUSD",
                None,
                {"technical": "bullish"},
                None,
                {},
            )
            assert (await sah_mod.evaluate_debate_candidate_and_levels(None, None, "EURUSD", 1.10))[0] is False

            # finalize_single_asset_result (custom bracket_options, result lot_size, no verification_ledger, delete fails, ES fail, ES None)
            fin_port = SimpleNamespace(
                delete_system_config=AsyncMock(side_effect=RuntimeError("del err")),
                get_ohlcv_bars=AsyncMock(return_value=[{"close": 1.1}]),
                create_prescreen_log=AsyncMock(),
            )
            ana_port_mod.register_analysis_data_port_factory(lambda _s: fin_port)
            mp.setattr(sah_mod, "get_trading_event_store_cls", lambda: None)
            await sah_mod.finalize_single_asset_result(
                db_session, "EURUSD", None, 54, "wait", 0.5, 0.1, {}, SimpleNamespace(), {}, None
            )
            mp.setattr(
                sah_mod,
                "get_trading_event_store_cls",
                lambda: SimpleNamespace(emit=AsyncMock(side_effect=RuntimeError("es boom"))),
            )
            fin = await sah_mod.finalize_single_asset_result(
                db_session,
                symbol="EURUSD",
                analysis=None,
                analysis_id=55,
                decision="buy",
                confidence=0.8,
                elapsed=1.2,
                result={"success": True, "lot_size": 0.42},
                active_client=SimpleNamespace(),
                specialist_biases={},
                precomputed_bracket_options={"only_partial": 1},
            )
            assert fin["lot_size"] == 0.42 and fin["bracket_options"] == {"only_partial": 1}
            fin2 = await sah_mod.finalize_single_asset_result(
                db_session,
                symbol="EURUSD",
                analysis=None,
                analysis_id=56,
                decision="wait",
                confidence=0.5,
                elapsed=0.2,
                result={"success": True},
                active_client=SimpleNamespace(verification_ledger=SimpleNamespace(get_last_execution=lambda _k: None)),
                specialist_biases={},
                precomputed_bracket_options=None,
            )
            assert "lot_size" not in fin2
            ana_port_mod.register_analysis_data_port_factory(lambda _s: None)
            mem_port_mod.register_memory_store_port_factory(lambda _s: None)
            await sah_mod.finalize_single_asset_result(
                db_session,
                symbol="EURUSD",
                analysis=None,
                analysis_id=57,
                decision="wait",
                confidence=0.5,
                elapsed=0.1,
                result={},
                active_client=SimpleNamespace(),
                specialist_biases={},
                precomputed_bracket_options=None,
            )
            await sah_mod.record_prescreen_outcome(db_session, "EURUSD", False, "flat")

            # 2. PerAssetRunner.run_one comprehensive paths
            runner = _make_runner(
                {
                    "trading": {
                        "symbols": ["EURUSD"],
                        "always_open_assets": ["BTCUSD"],
                        "cost_mode": "lite",
                        "per_asset_cooldown_seconds": 3600,
                    },
                    "analysis": {
                        "debate": {"enabled": True},
                        "agentic": {"enabled": True},
                        "use_specialist_pipeline": True,
                    },
                }
            )
            runner._last_analysis_time["EURUSD"] = now - timedelta(seconds=10)
            res_cd = await runner.run_one(db_session, "EURUSD", skip_cooldown=False)
            assert res_cd["skipped_by_cooldown"] is True

            mp.setattr(
                pf_mod.PreFlightTurnGate, "evaluate_preconditions", AsyncMock(return_value=(False, "gate blocked"))
            )
            res_pf = await runner.run_one(db_session, "EURUSD", skip_cooldown=True)
            assert res_pf["decision"] == "wait" and "gate blocked" in res_pf["rationale"]

            mp.setattr(pf_mod.PreFlightTurnGate, "evaluate_preconditions", AsyncMock(return_value=(True, "")))
            mp.setattr(
                runner,
                "_check_brief_freshness_and_quality",
                AsyncMock(return_value=({"success": True, "decision": "wait", "skipped_no_brief": True}, None, [])),
            )
            assert (await runner.run_one(db_session, "EURUSD", skip_cooldown=True))["skipped_no_brief"] is True

            brief_ok = SimpleNamespace(
                id=9, confidence=0.8, structured_json=json.dumps({"regime_classification": {"EURUSD": "TRENDING"}})
            )
            mp.setattr(
                runner,
                "_check_brief_freshness_and_quality",
                AsyncMock(return_value=(None, brief_ok, [("INFO", "val")])),
            )
            mp.setattr(runner, "_compute_ssvp_coherence", AsyncMock(return_value="COH"))
            mp.setattr(utc_mod, "compute_unified_confluence_threshold", AsyncMock(return_value=(7, "ok")))
            mp.setattr(
                ii_mod, "resolve_instrument_identity", lambda sym: SimpleNamespace(canonical_symbol=sym, cot_code="EUR")
            )
            mp.setattr(runner, "_fetch_stage2_bundle", AsyncMock(return_value=("", {}, False, "")))
            mp.setattr(runner, "_build_stage2_context_blocks", AsyncMock(return_value=[]))
            mp.setattr(trc_mod, "classify_market_regime", AsyncMock(return_value={}))
            mp.setattr(
                sa_mod,
                "get_timesfm_engine",
                lambda: lambda _cfg: SimpleNamespace(get_latest_forecast=AsyncMock(return_value=None)),
            )
            mp.setattr(lm_mod.LayeredMemoryManager, "get_core_memory", AsyncMock(return_value=""))
            mp.setattr(runner, "_check_minimum_data_quality", AsyncMock(return_value=(False, "missing D1")))
            mp.setattr(
                pa_mod.PromptAssembler,
                "assemble_stage2_agentic",
                lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ag err")),
            )
            mp.setattr(runner, "_compose_stage2_system_prompt", lambda *_a, **_kw: (("SYS", "DYN"), None))
            assert "missing D1" in (await runner.run_one(db_session, "EURUSD", skip_cooldown=True))["rationale"]

            # Aborted prompt + standard mode coherence fail + prescreen skip + stale data
            mp.setattr(
                runner,
                "_compose_stage2_system_prompt",
                lambda *_a, **_kw: ("", {"success": True, "decision": "wait", "aborted_prompt": True}),
            )
            assert (await runner.run_one(db_session, "EURUSD", skip_cooldown=True))["aborted_prompt"] is True

            mp.setattr(runner, "_compose_stage2_system_prompt", lambda *_a, **_kw: (("SYS", "DYN"), None))
            mp.setattr(runner, "_build_user_message", lambda _sym: "USER")
            mp.setattr(runner, "_build_trimmed_user_message", lambda _sym: "TRIM")
            mp.setattr(runner, "_check_minimum_data_quality", AsyncMock(return_value=(True, "ok")))
            runner.settings["trading"]["cost_mode"] = "standard"
            mp.setattr(runner, "_check_data_coherence_for_analysis", AsyncMock(return_value=(False, "incoherent")))
            assert "incoherent" in (await runner.run_one(db_session, "EURUSD", skip_cooldown=True))["rationale"]

            mp.setattr(runner, "_check_data_coherence_for_analysis", AsyncMock(return_value=(True, "ok")))
            mp.setattr(runner, "_run_prescreen", AsyncMock(return_value=(False, "quiet market")))
            assert (await runner.run_one(db_session, "EURUSD", skip_cooldown=True))["skipped_by_prescreen"] is True

            mp.setattr(runner, "_run_prescreen", AsyncMock(return_value=(True, "")))
            mp.setattr(runner, "_verify_data_currency", AsyncMock(return_value=(False, "stale h4")))
            assert "stale h4" in (await runner.run_one(db_session, "EURUSD", skip_cooldown=True))["rationale"]

            # Full happy run_one with bundle, TimesFM, WorkingScratchpad, agentic prompt, specialists, prefetch normalization, rate_limiter, thinking_budget cap (<0.45), vision, chop block, recover -> market_regime -> finalize
            mp.setattr(runner, "_verify_data_currency", AsyncMock(return_value=(True, "ok")))
            mp.setattr(
                runner,
                "_fetch_stage2_bundle",
                AsyncMock(
                    return_value=(
                        "BUNDLE",
                        {
                            "market_regime": {"EURUSD": {"regime": "BULL"}},
                            "get_price_history_H4": [{"close": 1.1}],
                            "price_history_H1": [{"close": 1.1}],
                            "smc_zones_H4": {"zones": [1]},
                            "structure_breaks_H4": {"breaks": [1]},
                            "swing_points_H4": {"swings": [1]},
                            "technical_indicators_H4": {"rsi": 50},
                            "get_vix": {"vix": 18.0},
                            "get_fundamental_brief": {"macro_narrative": "bull"},
                            "user_chart_vision_image": {"data": "b64"},
                            "bad_item": {"error": "err"},
                            "scalar_item": 1,
                        },
                        True,
                        "GUIDE",
                    )
                ),
            )
            mp.setattr(runner, "_build_stage2_context_blocks", AsyncMock(return_value=[("BLOCK", "BODY")]))
            mp.setattr(runner, "_fetch_precomputed_data", AsyncMock(return_value="PRECOMP"))
            mp.setattr(
                runner,
                "_execute_specialist_debate_pipeline",
                AsyncMock(
                    return_value=(
                        "SPEC",
                        {"technical": "bullish", "macro": "bullish"},
                        {"technical": "high"},
                        {"technical": 1.0},
                    )
                ),
            )
            mp.setattr(trc_mod, "classify_market_regime", AsyncMock(return_value={"regime": "TRENDING_BULL"}))
            mp.setattr(
                trc_mod,
                "compute_bollinger_donchian_chop",
                AsyncMock(return_value={"chop_block": True, "reason": "squeeze"}),
            )
            mp.setattr(si_mod, "get_current_market_session", lambda _dt: {"active_sessions": ["LDN", "NY"]})
            mp.setattr(
                at_mod,
                "compute_factor_effectiveness",
                AsyncMock(return_value={"insufficient_data": False, "dropped_factors": ["f1"]}),
            )
            mp.setattr(
                dl_mod.DecisionLogger,
                "get_recent_lessons",
                AsyncMock(
                    return_value={
                        "real_trades": [
                            {
                                "decision": "buy",
                                "profitable": True,
                                "tags": "t",
                                "next_adjustment": "hold",
                                "specific_lesson": "L1",
                                "reflection": "Ref1",
                            }
                        ],
                        "paper_whatifs": [
                            {
                                "decision": "sell",
                                "reason_rejected": "r",
                                "direction_correct": False,
                                "tags": "t",
                                "next_adjustment": "hold",
                                "specific_lesson": "S1",
                                "reflection": "R1",
                            }
                        ],
                    }
                ),
            )
            mp.setattr(
                dl_mod.DecisionLogger,
                "get_global_lessons",
                AsyncMock(return_value=[{"symbol": "GBPUSD", "lesson": "GL"}]),
            )
            mp.setattr(cw_mod.ChronicleWriter, "get_chronicle_for_symbol", AsyncMock(return_value="CHRON"))
            mp.setattr(sa_mod, "compute_prompt_invariants", AsyncMock(return_value=(1.10, 0.01, 0.02)))
            mp.setattr(
                sa_mod,
                "get_timesfm_engine",
                lambda: (
                    lambda _cfg: SimpleNamespace(
                        get_latest_forecast=AsyncMock(return_value={"quantiles": {"0.5": 1.105}})
                    )
                ),
            )
            mp.setattr(
                timesfm_mod.TimesFMAlphaCalculator, "calculate_skew_from_quantiles", lambda *_a, **_kw: {"valid": True}
            )
            mp.setattr(timesfm_mod.TimesFMAlphaCalculator, "format_for_prompt", lambda *_a, **_kw: "TFM_BLOCK")
            mp.setattr(wsp_mod.WorkingScratchpad, "clear", lambda _sym: None)
            mp.setattr(wsp_mod.WorkingScratchpad, "update_scratchpad", lambda _sym, _d: None)
            mp.setattr(sa_mod, "get_claude_rate_limiter_cls", lambda: SimpleNamespace(acquire_session_slot=AsyncMock()))
            mp.setattr(
                sa_mod,
                "get_adaptive_thinking_allocator_cls",
                lambda: SimpleNamespace(compute_symbol_budget=lambda **_kw: 8000),
            )
            mp.setattr(lm_mod.LayeredMemoryManager, "get_core_memory", AsyncMock(return_value="CORE"))
            mp.setattr(pa_mod.PromptAssembler, "assemble_stage2_agentic", lambda _self, **_kw: ("AG_SYS", "AG_USR"))
            mp.setattr(
                runner,
                "_recover_missing_analysis",
                AsyncMock(
                    return_value=SimpleNamespace(
                        id=301,
                        decision="buy",
                        confidence=0.8,
                        stop_loss=1.09,
                        take_profit=1.12,
                        rationale="Rec",
                        confluence_score=8,
                        priced_in_score=4,
                        invalidation="below 1.09",
                    )
                ),
            )
            mp.setattr(runner, "_post_process_analysis_verifications", AsyncMock(return_value=("buy", 0.8)))
            mp.setattr(rt_port_mod, "commit_session", AsyncMock())
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_system_config=AsyncMock(return_value=None),
                    get_latest_asset_analysis_entity=AsyncMock(
                        side_effect=[
                            SimpleNamespace(
                                id=401, decision="buy", confidence=0.8, stop_loss=1.09, take_profit=1.12, rationale="ok"
                            ),
                            None,
                            None,
                            None,
                            None,
                        ]
                    ),
                    get_ohlcv_bars=AsyncMock(return_value=[]),
                    get_latest_indicator=AsyncMock(return_value=None),
                    get_active_smc_zones=AsyncMock(return_value={}),
                    get_sr_zones=AsyncMock(return_value=[]),
                    delete_system_config=AsyncMock(),
                )
            )
            mem_port_mod.register_memory_store_port_factory(
                lambda _s: SimpleNamespace(
                    get_activity_logs_by_category=AsyncMock(return_value=[{"description": "Comp"}]),
                    log_activity=AsyncMock(),
                )
            )

            cli_run = SimpleNamespace(
                model="primary-m",
                provider_name="anthropic",
                thinking_budget=2000,
                max_tool_turns=10,
                set_thinking_budget=lambda v: None,
                run_agent=AsyncMock(
                    side_effect=[
                        {"success": True, "analysis_id": 401, "tool_calls_made": 1, "turns": 2},
                        {"success": True, "analysis_id": 402, "tool_calls_made": 0, "turns": 1},
                        {"success": False, "is_billing_error": True, "tool_calls_made": 0, "turns": 1},
                        {"success": True, "tool_calls_made": 0, "turns": 1},
                    ]
                ),
                verification_ledger=SimpleNamespace(
                    get_last_execution=lambda _k: {"result": {"recommended_lots": 0.1}}
                ),
            )
            runner.primary_client = cli_run
            runner.client = cli_run
            runner.tool_executor = SimpleNamespace(bracket_options=None)
            res_full = await runner.run_one(
                db_session,
                "EURUSD",
                skip_cooldown=True,
                extra_context="Market Regime: TRENDING\n",
                stage1_confidence=0.85,
            )
            assert res_full["success"] is True and res_full["decision"] == "buy"

            # Expired cooldown + non-agentic + empty context_blocks/guidance + timesfm invalid + bad te + lite bypass + chronicle empty/err + vol disabled + billing recovery
            runner._last_analysis_time["EURUSD"] = now - timedelta(minutes=120)
            runner.settings["analysis"]["agentic"]["enabled"] = False
            runner.settings["trading"]["cost_mode"] = "lite"
            runner.settings["trading"]["edge_strategy"] = {"volatility_regime": {"enabled": False}}

            class _BadTe:
                def __setattr__(self, n: str, _v: Any) -> None:
                    raise RuntimeError("te bad")

            runner.tool_executor = _BadTe()
            mp.setattr(
                timesfm_mod.TimesFMAlphaCalculator, "calculate_skew_from_quantiles", lambda *_a, **_kw: {"valid": False}
            )
            mp.setattr(
                wsp_mod.WorkingScratchpad,
                "update_scratchpad",
                lambda _sym, _d: (_ for _ in ()).throw(RuntimeError("ws err")),
            )
            mp.setattr(runner, "_build_stage2_context_blocks", AsyncMock(return_value=[]))
            mp.setattr(
                runner,
                "_fetch_stage2_bundle",
                AsyncMock(
                    return_value=(
                        "BUNDLE",
                        {
                            "market_regime": {"regime": "FALLBACK"},
                            "get_volatility_regime": {"regime": "ranging"},
                            "get_technical_indicators": "not-dict",
                            "none_item": None,
                        },
                        True,
                        "",
                    )
                ),
            )
            mp.setattr(trc_mod, "classify_market_regime", AsyncMock(return_value={}))
            mp.setattr(at_mod, "compute_factor_effectiveness", AsyncMock(side_effect=RuntimeError("eff err")))
            mp.setattr(
                dl_mod.DecisionLogger,
                "get_recent_lessons",
                AsyncMock(return_value={"real_trades": [], "paper_whatifs": []}),
            )
            mp.setattr(
                cw_mod.ChronicleWriter,
                "get_chronicle_for_symbol",
                AsyncMock(return_value="No specific macro chronicle"),
            )
            mp.setattr(cw_mod.ChronicleWriter, "get_chronicle_context", AsyncMock(return_value="FALLBACK_CHRON"))
            mp.setattr(runner, "_execute_specialist_debate_pipeline", AsyncMock(return_value=("SPEC", None, {}, {})))
            mp.setattr(
                sa_mod,
                "get_claude_rate_limiter_cls",
                lambda: SimpleNamespace(acquire_session_slot=AsyncMock(side_effect=RuntimeError("rl err"))),
            )
            mp.setattr(si_mod, "get_current_market_session", lambda _dt: {})
            mp.setattr(
                sa_mod,
                "handle_billing_fallback",
                AsyncMock(return_value={"success": True, "decision": "wait", "tool_calls_made": 0, "turns": 1}),
            )
            mp.setattr(runner, "_recover_missing_analysis", AsyncMock(return_value=None))
            res_na = await runner.run_one(db_session, "EURUSD", skip_cooldown=False, stage1_confidence=0.35)
            assert res_na["success"] is True

            # Extra lean run: empty context_blocks w/ agentic, raw_bundle_data=None, timesfm None, rate_limiter None, empty chronicle -> empty extra_context before compressed_logs
            runner._last_analysis_time = {}
            runner.settings["analysis"]["agentic"]["enabled"] = True
            runner.settings["trading"]["edge_strategy"] = {"volatility_regime": {"enabled": True}}
            runner.tool_executor = None
            mp.setattr(runner, "_check_brief_freshness_and_quality", AsyncMock(return_value=(None, brief_ok, [])))
            mp.setattr(sa_mod, "get_timesfm_engine", lambda: None)
            mp.setattr(sa_mod, "get_claude_rate_limiter_cls", lambda: None)
            mp.setattr(runner, "_fetch_stage2_bundle", AsyncMock(return_value=("", None, False, "")))
            mp.setattr(trc_mod, "classify_market_regime", AsyncMock(side_effect=RuntimeError("reg err")))
            mp.setattr(dl_mod.DecisionLogger, "get_global_lessons", AsyncMock(return_value=[]))
            mp.setattr(cw_mod.ChronicleWriter, "get_chronicle_for_symbol", AsyncMock(return_value=""))
            mp.setattr(cw_mod.ChronicleWriter, "get_chronicle_context", AsyncMock(return_value=""))
            mp.setattr(
                runner,
                "_recover_missing_analysis",
                AsyncMock(
                    return_value=SimpleNamespace(
                        id=301,
                        decision="buy",
                        confidence=0.8,
                        stop_loss=1.09,
                        take_profit=1.12,
                        rationale="Rec",
                        confluence_score=8,
                        priced_in_score=4,
                        invalidation="below 1.09",
                    )
                ),
            )
            res_lean = await runner.run_one(
                db_session, "EURUSD", skip_cooldown=True, bypass_prescreen=True, stage1_confidence=0.85
            )
            assert res_lean["success"] is True

            # Extra runs covering empty context_blocks non-agentic, paper_whatifs-only, real_trades-only, DecisionLogger err, _BadTe specialist attach err, ToolExecutor None after init err, timesfm err, raw_bundle_data=None + chronicle, alloc raises
            cli_run.run_agent = AsyncMock(
                return_value={"success": True, "analysis_id": 402, "tool_calls_made": 0, "turns": 1}
            )
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_system_config=AsyncMock(return_value=None),
                    get_latest_asset_analysis_entity=AsyncMock(
                        return_value=SimpleNamespace(
                            id=401, decision="buy", confidence=0.8, stop_loss=1.09, take_profit=1.12, rationale="ok"
                        )
                    ),
                    get_ohlcv_bars=AsyncMock(return_value=[]),
                    get_latest_indicator=AsyncMock(return_value=None),
                    get_active_smc_zones=AsyncMock(return_value={}),
                    get_sr_zones=AsyncMock(return_value=[]),
                    delete_system_config=AsyncMock(),
                )
            )
            runner.settings["analysis"]["agentic"]["enabled"] = False
            mp.setattr(
                sa_mod, "get_timesfm_engine", lambda: lambda _cfg: (_ for _ in ()).throw(RuntimeError("tfm err"))
            )
            mp.setattr(
                runner,
                "_fetch_stage2_bundle",
                AsyncMock(return_value=("BUNDLE", {"get_technical_indicators": "not-dict"}, True, "GUIDE")),
            )
            mp.setattr(
                dl_mod.DecisionLogger,
                "get_recent_lessons",
                AsyncMock(
                    return_value={
                        "real_trades": [],
                        "paper_whatifs": [
                            {
                                "decision": "sell",
                                "reason_rejected": "r",
                                "direction_correct": False,
                                "tags": "t",
                                "reflection": "R1",
                            }
                        ],
                    }
                ),
            )
            mp.setattr(
                dl_mod.DecisionLogger,
                "get_global_lessons",
                AsyncMock(return_value=[{"symbol": "USDJPY", "lesson": "GL2"}]),
            )
            mp.setattr(cw_mod.ChronicleWriter, "get_chronicle_for_symbol", AsyncMock(return_value="CHRON"))
            runner.settings["trading"]["edge_strategy"] = {}
            runner.tool_executor = _BadTe()
            mp.setattr(
                sa_mod, "get_adaptive_thinking_allocator_cls", lambda: (_ for _ in ()).throw(RuntimeError("alloc err"))
            )
            await runner.run_one(
                db_session, "EURUSD", skip_cooldown=True, bypass_prescreen=True, stage1_confidence=0.85
            )

            runner.settings["analysis"]["agentic"]["enabled"] = True
            runner.tool_executor = None
            mp.setattr(te_mod, "ToolExecutor", lambda **_kw: (_ for _ in ()).throw(RuntimeError("te init err")))
            mp.setattr(
                dl_mod.DecisionLogger,
                "get_recent_lessons",
                AsyncMock(
                    return_value={
                        "real_trades": [{"decision": "buy", "profitable": True, "tags": "t", "reflection": "Ref1"}],
                        "paper_whatifs": [],
                    }
                ),
            )
            mp.setattr(
                sa_mod,
                "get_adaptive_thinking_allocator_cls",
                lambda: SimpleNamespace(compute_symbol_budget=lambda **_kw: 8000),
            )
            await runner.run_one(
                db_session, "EURUSD", skip_cooldown=True, bypass_prescreen=True, stage1_confidence=0.85
            )

            # None recovery (753->756) + raw_bundle_data=None with non-empty chronicle (479->484) + DecisionLogger err (496-497)
            mp.setattr(runner, "_fetch_stage2_bundle", AsyncMock(return_value=("", None, False, "")))
            ana_port_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_system_config=AsyncMock(return_value=None),
                    get_latest_asset_analysis_entity=AsyncMock(return_value=None),
                    get_ohlcv_bars=AsyncMock(return_value=[]),
                    get_latest_indicator=AsyncMock(return_value=None),
                    get_active_smc_zones=AsyncMock(return_value={}),
                    get_sr_zones=AsyncMock(return_value=[]),
                    delete_system_config=AsyncMock(),
                )
            )
            mp.setattr(runner, "_recover_missing_analysis", AsyncMock(return_value=None))
            res_nrec = await runner.run_one(
                db_session, "EURUSD", skip_cooldown=True, bypass_prescreen=True, stage1_confidence=0.85
            )
            assert res_nrec["analysis_id"] is None
            mp.setattr(dl_mod.DecisionLogger, "get_recent_lessons", AsyncMock(side_effect=RuntimeError("dl err")))
            await runner.run_one(
                db_session, "EURUSD", skip_cooldown=True, bypass_prescreen=True, stage1_confidence=0.85
            )

            # Third run_one: empty bundle -> bundle_success False, context_blocks non-empty w/ agentic (379), Chronicle err (481-482), secondary client, failed run_agent + billing fail
            runner._last_analysis_time = {}
            runner.tool_executor = SimpleNamespace(bracket_options=None)
            mp.setattr(runner, "_build_stage2_context_blocks", AsyncMock(return_value=[("BLOCK", "BODY")]))
            mp.setattr(
                runner,
                "_fetch_stage2_bundle",
                AsyncMock(
                    return_value=(
                        "",
                        {
                            "market_regime": {"EURUSD": "BEAR"},
                            "get_volatility_regime": {"regime": "ranging"},
                            "get_technical_indicators": {"adx": 12.0},
                        },
                        False,
                        "",
                    )
                ),
            )
            mp.setattr(
                dl_mod.DecisionLogger,
                "get_recent_lessons",
                AsyncMock(return_value={"real_trades": [], "paper_whatifs": []}),
            )
            mp.setattr(
                cw_mod.ChronicleWriter, "get_chronicle_for_symbol", AsyncMock(side_effect=RuntimeError("chron err"))
            )
            mp.setattr(
                sa_mod,
                "handle_billing_fallback",
                AsyncMock(return_value={"success": False, "error": "agent failed", "tool_calls_made": 0, "turns": 1}),
            )
            mp.setattr(trc_mod, "compute_bollinger_donchian_chop", AsyncMock(side_effect=RuntimeError("chop err")))
            mp.setattr(
                si_mod, "get_current_market_session", lambda _dt: (_ for _ in ()).throw(RuntimeError("sess err"))
            )
            runner.secondary_client = SimpleNamespace(
                model="sec-m",
                thinking_budget=1000,
                run_agent=AsyncMock(
                    return_value={"success": False, "error": "agent failed", "tool_calls_made": 0, "turns": 1}
                ),
            )
            res_fail = await runner.run_one(
                db_session,
                "EURUSD",
                skip_cooldown=False,
                is_secondary=True,
                bypass_prescreen=True,
                stage1_confidence=0.35,
            )
            assert res_fail["success"] is False

            # CancelledError inside chop check propagates cleanly
            mp.setattr(trc_mod, "compute_bollinger_donchian_chop", AsyncMock(side_effect=asyncio.CancelledError()))
            with pytest.raises(asyncio.CancelledError):
                await runner.run_one(
                    db_session, "EURUSD", skip_cooldown=True, bypass_prescreen=True, use_session_trigger_client=True
                )
    finally:
        clock.reset_to_system_time()
        _restore_ports()
