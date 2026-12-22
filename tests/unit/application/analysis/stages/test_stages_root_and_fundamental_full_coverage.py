"""Full branch and statement coverage tests for root stage modules."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import importlib
import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

import monika.application.analysis.calculators.daily_range_calculator as drc_mod
import monika.application.analysis.debate.macro_bear_analyst as bear_mod
import monika.application.analysis.debate.macro_bull_analyst as bull_mod
import monika.application.analysis.debate.macro_debate_validator as deb_val_mod
import monika.application.analysis.debate.macro_judge as judge_mod
import monika.application.analysis.event_broadcaster as ev_bcast_mod
import monika.application.analysis.memory.chronicle_writer as cw_mod
import monika.application.analysis.memory.layered_memory as lm_mod
import monika.application.analysis.prompt.prompt_assembler as pa_mod
import monika.application.analysis.stages.fundamental_fallback as ffb_mod
import monika.application.analysis.stages.fundamental_stage as fs_mod
import monika.application.analysis.stages.fundamental_stage_escalation as fesc_mod
import monika.application.analysis.stages.fundamental_stage_finalize as ffin_mod
import monika.application.analysis.stages.fundamental_stage_helpers as fhelp_mod
import monika.application.analysis.stages.fundamental_stage_setup as fset_mod
import monika.application.analysis.stages.preflight_gate as pf_mod
import monika.application.analytics.analysis_tracker as at_mod
import monika.application.skills.unified_runtime as ur_mod
import monika.core.primitives.clock as clock
import monika.domain.ports.analysis_repository as ana_repo_mod
import monika.domain.ports.macro_data_port as macro_port_mod
import monika.domain.ports.memory_store_port as mem_port_mod
from monika.application.analysis.stages.fundamental_debate import run_macro_debate
from monika.application.analysis.stages.fundamental_fallback import (
    generate_deterministic_fallback_brief,
    patch_brief,
)
from monika.application.analysis.stages.fundamental_stage import FundamentalStage
from monika.application.analysis.stages.preflight_gate import PreFlightTurnGate


@asynccontextmanager
async def _scope_for(session: Any):
    yield session


def _restore_ports() -> None:
    from monika.application.bootstrap import ensure_infra_ports_registered

    ensure_infra_ports_registered()


@pytest.mark.asyncio
async def test_preflight_gate_full_branches(monkeypatch: pytest.MonkeyPatch, db_session: Any) -> None:
    now = datetime(2026, 9, 4, 14, 30, tzinfo=timezone.utc)
    clock.reset_to_system_time()
    try:
        # Unknown 6-char vs unknown <6-char currency resolution, macro None vs events vs exception
        macro_port_mod.register_macro_data_port_factory(lambda _s: None)
        assert await PreFlightTurnGate.check_high_impact_news(db_session, "USDCAD", now) == (False, None)
        assert await PreFlightTurnGate.check_high_impact_news(db_session, "SPX", now) == (False, None)

        class _MacroEvents:
            def __init__(self, events: list[dict[str, Any]] | None = None, boom: bool = False) -> None:
                self._events = events or []
                self._boom = boom

            async def get_economic_calendar(self, **_kw: Any) -> list[dict[str, Any]]:
                if self._boom:
                    raise RuntimeError("cal fail")
                return self._events

        macro_port_mod.register_macro_data_port_factory(
            lambda _s: _MacroEvents([{"currency": "USD", "impact": "CRITICAL", "event_name": "NFP"}])
        )
        near, title = await PreFlightTurnGate.check_high_impact_news(db_session, "EURUSD", now)
        assert near is True and "NFP" in (title or "")

        macro_port_mod.register_macro_data_port_factory(
            lambda _s: _MacroEvents([{"currency": "JPY", "impact": "low", "event_name": "Minor"}])
        )
        assert await PreFlightTurnGate.check_high_impact_news(db_session, "EURUSD", now) == (False, None)

        macro_port_mod.register_macro_data_port_factory(lambda _s: _MacroEvents(boom=True))
        near_err, msg_err = await PreFlightTurnGate.check_high_impact_news(db_session, "EURUSD", now)
        assert near_err is True and "Economic calendar error" in (msg_err or "")

        # MT5 client factory None / raising
        with monkeypatch.context() as mp:
            mp.setattr(pf_mod, "create_mt5_client", lambda _cfg: (_ for _ in ()).throw(RuntimeError("no mt5")))
            ok, reason = await PreFlightTurnGate.evaluate_preconditions(
                None, "EURUSD", settings={}, mt5_client=None, override_time=now
            )
            assert ok is True and reason is None

            # get_latest_tick missing, raising, tick None in live vs dry-run
            no_tick_fn_client = SimpleNamespace()
            mp.setattr(pf_mod, "create_mt5_client", lambda _cfg: no_tick_fn_client)
            ok_live, reason_live = await PreFlightTurnGate.evaluate_preconditions(
                None,
                "EURUSD",
                settings={"trading": {"auto_execute": True, "dry_run": False}},
                mt5_client=None,
                override_time=now,
            )
            assert ok_live is False and "unavailable" in (reason_live or "")

            class _ErrMT5:
                async def get_latest_tick(self, _sym: str) -> Any:
                    raise RuntimeError("tick fail")

            ok_dry, _ = await PreFlightTurnGate.evaluate_preconditions(
                None, "EURUSD", settings={}, mt5_client=_ErrMT5(), override_time=now
            )
            assert ok_dry is True

            # Tick timestamps (None, datetime, non-numeric str), broker offsets (async method, error, attr), NaN/bad spread
            class _OffMT5:
                def __init__(self, tick: Any, offset_val: Any = 7200, err_offset: bool = False) -> None:
                    self._tick = tick
                    self._offset_val = offset_val
                    self._err_offset = err_offset

                async def get_latest_tick(self, _sym: str) -> Any:
                    return self._tick

                async def get_broker_utc_offset_seconds(self) -> Any:
                    if self._err_offset:
                        raise RuntimeError("offset err")
                    return self._offset_val

            dt_tick = SimpleNamespace(time=now + timedelta(hours=2), spread="bad-float")
            ok_bad_sp, bad_sp_reason = await PreFlightTurnGate.evaluate_preconditions(
                None,
                "EURUSD",
                settings={"trading": {"auto_execute": True, "dry_run": False}},
                mt5_client=_OffMT5(dt_tick, offset_val="non-num"),
                override_time=now,
            )
            assert ok_bad_sp is False and "Invalid or non-positive spread" in (bad_sp_reason or "")

            dt_tick2 = SimpleNamespace(time=now + timedelta(hours=2), spread=None)
            ok_none_sp, _ = await PreFlightTurnGate.evaluate_preconditions(
                None,
                "EURUSD",
                settings={},
                mt5_client=_OffMT5(dt_tick2, offset_val=7200),
                override_time=now,
            )
            assert ok_none_sp is True

            ok_off_err, _ = await PreFlightTurnGate.evaluate_preconditions(
                None,
                "EURUSD",
                settings={},
                mt5_client=_OffMT5(SimpleNamespace(time=now.timestamp(), spread=float("nan")), err_offset=True),
                override_time=now,
            )
            assert ok_off_err is True

            ok_bad_ts, bad_ts_reason = await PreFlightTurnGate.evaluate_preconditions(
                None,
                "EURUSD",
                settings={},
                mt5_client=_OffMT5(SimpleNamespace(time="unknown", spread=float("nan")), err_offset=True),
                override_time=now,
            )
            assert ok_bad_ts is False and "quote timestamp" in (bad_ts_reason or "").lower()

            class _AttrMT5:
                _broker_utc_offset_seconds = 3600

                def __init__(self, tick_time: Any = None) -> None:
                    self._t = tick_time

                async def get_latest_tick(self, _sym: str) -> Any:
                    return SimpleNamespace(time=self._t, spread=10.0)

            assert (
                await PreFlightTurnGate.evaluate_preconditions(
                    None, "EURUSD", settings={}, mt5_client=_AttrMT5(None), override_time=now
                )
            )[0] is True
            assert (
                await PreFlightTurnGate.evaluate_preconditions(
                    None, "EURUSD", settings={}, mt5_client=_AttrMT5(now.timestamp() + 3600), override_time=now
                )
            )[0] is True

            class _BareTickMT5:
                async def get_latest_tick(self, _sym: str) -> Any:
                    return SimpleNamespace(time=now.timestamp(), spread=10.0)

            assert (
                await PreFlightTurnGate.evaluate_preconditions(
                    None, "EURUSD", settings={}, mt5_client=_BareTickMT5(), override_time=now
                )
            )[0] is True

            # Asian session (04:00 UTC) spread > 2.5x vs <= 2.5x
            asian_time = datetime(2026, 9, 4, 4, 0, tzinfo=timezone.utc)
            asian_mt5 = _OffMT5(SimpleNamespace(time=asian_time.timestamp(), spread=30.0), offset_val=0)
            ok_asian, r_asian = await PreFlightTurnGate.evaluate_preconditions(
                None, "EURUSD", settings={}, mt5_client=asian_mt5, override_time=asian_time
            )
            assert ok_asian is False and "Off-peak Asian spread" in (r_asian or "")

            asian_ok_mt5 = _OffMT5(SimpleNamespace(time=asian_time.timestamp(), spread=12.0), offset_val=0)
            assert (
                await PreFlightTurnGate.evaluate_preconditions(
                    None, "EURUSD", settings={}, mt5_client=asian_ok_mt5, override_time=asian_time
                )
            )[0] is True

            # session != None -> high-impact news block & ADR branches (error, exhausted, room_rem <0.02, ok, exception)
            macro_port_mod.register_macro_data_port_factory(
                lambda _s: _MacroEvents([{"currency": "EUR", "impact": "high", "event_name": "ECB"}])
            )
            ok_news, r_news = await PreFlightTurnGate.evaluate_preconditions(
                db_session, "EURUSD", settings={}, mt5_client=asian_ok_mt5, override_time=asian_time
            )
            assert ok_news is False and "Freeze window" in (r_news or "")

            macro_port_mod.register_macro_data_port_factory(lambda _s: _MacroEvents([]))
            mp.setattr(drc_mod, "compute_daily_range_context", AsyncMock(return_value={"error": "no data"}))
            assert (
                await PreFlightTurnGate.evaluate_preconditions(
                    db_session, "EURUSD", settings={}, mt5_client=asian_ok_mt5, override_time=asian_time
                )
            )[0] is True

            mp.setattr(
                drc_mod,
                "compute_daily_range_context",
                AsyncMock(
                    return_value={
                        "today_range_pct_of_adr": 1.6,
                        "room_remaining_pct": 0.0,
                        "today_range_so_far": 0.02,
                        "adr": 0.01,
                    }
                ),
            )
            ok_adr, r_adr = await PreFlightTurnGate.evaluate_preconditions(
                db_session, "EURUSD", settings={}, mt5_client=asian_ok_mt5, override_time=asian_time
            )
            assert ok_adr is False and "Daily range exhausted" in (r_adr or "")

            mp.setattr(
                drc_mod,
                "compute_daily_range_context",
                AsyncMock(
                    return_value={
                        "today_range_pct_of_adr": 0.96,
                        "room_remaining_pct": 0.01,
                        "today_range_so_far": 0.01,
                        "adr": 0.01,
                    }
                ),
            )
            assert (
                await PreFlightTurnGate.evaluate_preconditions(
                    db_session, "EURUSD", settings={}, mt5_client=asian_ok_mt5, override_time=asian_time
                )
            )[0] is False

            mp.setattr(
                drc_mod,
                "compute_daily_range_context",
                AsyncMock(return_value={"today_range_pct_of_adr": 0.5, "room_remaining_pct": 0.5}),
            )
            assert (
                await PreFlightTurnGate.evaluate_preconditions(
                    db_session, "EURUSD", settings={}, mt5_client=asian_ok_mt5, override_time=asian_time
                )
            )[0] is True

            mp.setattr(drc_mod, "compute_daily_range_context", AsyncMock(side_effect=RuntimeError("adr err")))
            assert (
                await PreFlightTurnGate.evaluate_preconditions(
                    db_session, "EURUSD", settings={}, mt5_client=asian_ok_mt5, override_time=asian_time
                )
            )[0] is True
    finally:
        clock.reset_to_system_time()
        _restore_ports()


@pytest.mark.asyncio
async def test_fundamental_stage_helpers_and_debate_and_fallback(
    monkeypatch: pytest.MonkeyPatch, db_session: Any
) -> None:
    now = datetime(2026, 9, 4, 14, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(now)
    try:
        # helpers: _classify_stage1_with_prompt TypeError fallback with state!=None + _compose + ImportError branch
        class _TypeErrClient:
            async def classify_json(self, **kw: Any) -> dict[str, Any]:
                if "task_role" in kw:
                    raise TypeError("unexpected kwarg")
                return {"state_seen": kw.get("state")}

        res_cls = await fhelp_mod._classify_stage1_with_prompt(
            _TypeErrClient(),
            prompt="p",
            system_prompt="s",
            schema={},
            decision_questions=None,
            task_role="role",
            state="S1",
        )
        assert res_cls == {"state_seen": "S1"}
        res_cls_none = await fhelp_mod._classify_stage1_with_prompt(
            _TypeErrClient(),
            prompt="p",
            system_prompt="s",
            schema={},
            decision_questions=None,
            task_role="role",
            state=None,
        )
        assert res_cls_none == {"state_seen": None}

        with monkeypatch.context() as mp:
            mp.setattr(
                fhelp_mod, "get_skills_runtime", lambda: SimpleNamespace(compose_skills_prompt=lambda *a, **kw: "OK")
            )
            assert callable(fhelp_mod._compose) and fhelp_mod._compose("macro_analysis_framework") == "OK"

            mp.setitem(sys.modules, "monika.application.skills.unified_runtime", None)
            reloaded = importlib.reload(fhelp_mod)
            assert reloaded._compose is None
        importlib.reload(fhelp_mod)

        # fundamental_debate: chronicle_bullets success/err, prefetched_data variants, bull/bear fail, ToolExecutor err,
        # brief.structured_json empty, internal_hallucination, DXY/USD contradictions, outer exception
        stage = FundamentalStage.__new__(FundamentalStage)
        stage.settings = {"agent_architecture": {"enable_debate": True}}
        stage._log = AsyncMock()
        stage.run = AsyncMock()

        brief = SimpleNamespace(
            id=11,
            structured_json=json.dumps({"currency_bias": {"USD": "bearish"}}),
            content_markdown="brief md",
            confidence=0.85,
            debate_bull_thesis="",
            debate_bear_thesis="",
            debate_winner="",
            debate_escalation_required=False,
        )

        with monkeypatch.context() as mp:
            mp.setattr(cw_mod.ChronicleWriter, "get_condensed_chronicle_bullets", AsyncMock(return_value="- Regime A"))
            mp.setattr(bull_mod, "run_bull_analyst", AsyncMock(return_value={"point": "bull"}))
            mp.setattr(bear_mod, "run_bear_analyst", AsyncMock(side_effect=RuntimeError("bear err")))
            mp.setattr(judge_mod, "run_macro_judge", AsyncMock(return_value={"winner": "BULL"}))
            mp.setattr(
                deb_val_mod,
                "validate_macro_judge_output",
                lambda *_a, **_kw: {
                    "winner": "BULL",
                    "legacy_winner": "BULL",
                    "dxy_bias": "bullish",
                    "risk_asset_bias": "bearish",
                    "bull_arguments_score": 8,
                    "bear_arguments_score": 4,
                    "escalation_required": False,
                    "internal_hallucination_detected": True,
                    "hallucination_reasons": ["mismatch"],
                    "rationale": "strong",
                },
            )
            import monika.application.analysis.tools.tool_executor as te_mod

            mp.setattr(te_mod, "ToolExecutor", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("te err")))
            out1 = await run_macro_debate(
                stage,
                db_session,
                brief,
                prefetched_data=json.dumps({"vix": 15, "other": 1}),
            )
            assert (
                out1["ran"] is True and out1["contradicts_usd_bias"] is True and out1["internal_hallucination"] is True
            )

            # Invalid JSON str prefetched_data, dict without macro keys, no structured_json, bearish dxy vs bullish USD
            mp.setattr(
                cw_mod.ChronicleWriter,
                "get_condensed_chronicle_bullets",
                AsyncMock(side_effect=RuntimeError("cw fail")),
            )
            brief_empty = SimpleNamespace(
                id=12,
                structured_json="",
                content_markdown="md",
                confidence=0.8,
                debate_bull_thesis="",
                debate_bear_thesis="",
                debate_winner="",
                debate_escalation_required=False,
            )
            out2 = await run_macro_debate(stage, db_session, brief_empty, prefetched_data="{bad-json")
            assert out2["ran"] is True

            brief_bull_usd = SimpleNamespace(
                id=13,
                structured_json=json.dumps({"currency_bias": {"USD": "bullish"}}),
                content_markdown="md",
                confidence=0.8,
                debate_bull_thesis="",
                debate_bear_thesis="",
                debate_winner="",
                debate_escalation_required=False,
            )
            mp.setattr(
                deb_val_mod,
                "validate_macro_judge_output",
                lambda *_a, **_kw: {
                    "winner": "BEAR",
                    "legacy_winner": "BEAR",
                    "dxy_bias": "bearish",
                    "risk_asset_bias": "bullish",
                    "bull_arguments_score": 3,
                    "bear_arguments_score": 8,
                    "escalation_required": True,
                    "internal_hallucination_detected": False,
                    "rationale": "bearish usd",
                },
            )
            stage.tool_executor = SimpleNamespace()
            out3 = await run_macro_debate(stage, db_session, brief_bull_usd, prefetched_data={"custom_only": 1})
            assert out3["contradicts_usd_bias"] is True

            mp.setattr(judge_mod, "run_macro_judge", AsyncMock(side_effect=RuntimeError("outer deb boom")))
            out4 = await run_macro_debate(stage, db_session, brief_bull_usd, prefetched_data=12345)
            assert out4["ran"] is False

        # fundamental_fallback: VIX risk-on (<18), risk-off (>25), invalid JSON string, dict input, ana_port None, create fail
        ana_repo_mod.register_analysis_data_port_factory(lambda _s: None)
        assert await generate_deterministic_fallback_brief(stage, db_session, {"vix": 15.0}) is None
        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: SimpleNamespace(create_fundamental_brief=AsyncMock(return_value={"id": 99}))
        )
        fb_on = await generate_deterministic_fallback_brief(stage, db_session, {"vix": {"current": 14.0}})
        assert fb_on is not None and fb_on.id == 99
        fb_off = await generate_deterministic_fallback_brief(stage, db_session, json.dumps({"vix": 28.0}))
        assert fb_off is not None
        fb_mix = await generate_deterministic_fallback_brief(stage, db_session, {"vix": 20.0})
        assert fb_mix is not None
        fb_bad = await generate_deterministic_fallback_brief(stage, db_session, "{bad")
        assert fb_bad is not None

        ana_repo_mod.register_analysis_data_port_factory(
            lambda _s: SimpleNamespace(create_fundamental_brief=AsyncMock(side_effect=RuntimeError("db fail")))
        )
        assert await generate_deterministic_fallback_brief(stage, db_session, None) is None

        # patch_brief: no brief -> calls stage.run(forced=True), empty structured_json, bad currency_bias_adjustments,
        # ana_port None, outer exception
        latest_calls = {"n": 0}

        class _PatchAnaPort:
            def __init__(self, mode: str = "normal") -> None:
                self._mode = mode

            async def get_latest_fundamental_brief(self) -> Any:
                latest_calls["n"] += 1
                if self._mode == "missing_then_ok":
                    return None if latest_calls["n"] == 1 else {"id": 55, "structured_json": ""}
                return {
                    "id": 50,
                    "generated_at": now,
                    "valid_until": None,
                    "content_markdown": "base md",
                    "structured_json": ""
                    if self._mode == "empty_json"
                    else json.dumps({"currency_bias": {"USD": "bullish"}}),
                    "confidence": 0.7,
                    "risk_sentiment": "mixed",
                    "macro_regime": "mixed",
                }

            async def create_fundamental_brief(self, payload: dict[str, Any]) -> dict[str, Any]:
                return {"id": 51, **payload}

        ana_repo_mod.register_analysis_data_port_factory(lambda _s: _PatchAnaPort("missing_then_ok"))
        patched_missing = await patch_brief(stage, db_session, "CPI beat")
        assert patched_missing is not None and patched_missing.id == 55

        with monkeypatch.context() as mp:
            mp.setattr(fs_mod, "get_client_for_task", lambda *_a, **_kw: SimpleNamespace())
            mp.setattr(
                ffb_mod,
                "invoke_validated_json_with_repair",
                AsyncMock(
                    return_value={
                        "has_thesis_changed": False,
                        "catalyst_impact": "MARKET_NOISE",
                        "revision_summary": "no change",
                        "currency_bias_adjustments": ["not-a-dict"],
                    }
                ),
            )
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _PatchAnaPort("empty_json"))
            p_list_adj = await patch_brief(stage, db_session, "minor noise")
            assert p_list_adj is not None and p_list_adj.id == 51

            mp.setattr(
                ffb_mod,
                "invoke_validated_json_with_repair",
                AsyncMock(
                    return_value={
                        "has_thesis_changed": True,
                        "catalyst_impact": "INVALIDATES_BIAS",
                        "revision_summary": "shift",
                        "currency_bias_adjustments": {"USD": None, "EUR": "unknown_val", "GBP": "bullish"},
                    }
                ),
            )
            p_dict_adj = await patch_brief(stage, db_session, "rate surprise")
            assert p_dict_adj is not None and p_dict_adj.id == 51

            # Raise after current_brief fetched -> outer except returns current_brief
            mp.setattr(
                ffb_mod,
                "invoke_validated_json_with_repair",
                AsyncMock(side_effect=RuntimeError("llm boom")),
            )
            p_err = await patch_brief(stage, db_session, "err")
            assert p_err is not None and p_err.id == 50

        # ana_port None -> runs full stage fallback and returns None
        ana_repo_mod.register_analysis_data_port_factory(lambda _s: None)
        assert await patch_brief(stage, db_session, "none port") is None
    finally:
        clock.reset_to_system_time()
        _restore_ports()


@pytest.mark.asyncio
async def test_fundamental_stage_setup_escalation_finalize_and_run_full(
    monkeypatch: pytest.MonkeyPatch, db_session: Any
) -> None:
    now = datetime(2026, 9, 4, 15, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(now)
    try:
        stage = FundamentalStage.__new__(FundamentalStage)
        stage.settings = {
            "analysis": {
                "agentic": {"enabled": False},
                "enable_fallback_brief": True,
                "fundamental_max_retries": 0,
                "fundamental_retry_base_delay": 0,
            },
            "trading": {"caveman_mode": True, "stage1_self_consistency_enabled": True},
        }
        stage.client = SimpleNamespace(model="base-model", model_name="base-model", provider_name="google")
        stage.consent_callback = None
        stage.is_fallback_always_approved = None
        stage._log = AsyncMock()

        # 1. Setup: non-agentic tuple, PromptAssembler errors (_compose ok / raise / None, identity ok / raise, cache padding),
        # perf notes (short & long & err), factor effectiveness (data & err), chronicle (str & err), compressed_logs, core_mem
        with monkeypatch.context() as mp:
            mp.setattr(lm_mod.LayeredMemoryManager, "get_core_memory", AsyncMock(return_value="CORE MEM"))
            mp.setattr(
                pa_mod.PromptAssembler,
                "assemble_stage1_system_tuple",
                lambda _self, **_kw: ("STATIC", "DYNAMIC"),
            )
            mp.setattr(
                ur_mod,
                "get_skills_runtime",
                lambda: SimpleNamespace(load_skill_content=lambda k: "x" * 30 if k == "performance_notes" else "short"),
            )
            mp.setattr(
                at_mod,
                "compute_factor_effectiveness",
                AsyncMock(
                    return_value={
                        "insufficient_data": False,
                        "total_trades_analyzed": 20,
                        "factor_effectiveness": {
                            "fvg_sweep": {"assessment": "STRONG_PREDICTOR", "win_rate": 70.0, "total": 10},
                            "late_chase": {"assessment": "NEGATIVE_PREDICTOR", "win_rate": 25.0, "total": 8},
                        },
                    }
                ),
            )
            mp.setattr(cw_mod.ChronicleWriter, "get_chronicle_context", AsyncMock(return_value="CHRONICLE"))

            class _SetupMemPort:
                async def get_activity_logs_by_category(self, _cat: str, limit: int = 3) -> list[dict[str, Any]]:
                    return [{"description": None}, {"description": "CompLog1"}]

            mem_port_mod.register_memory_store_port_factory(lambda _s: _SetupMemPort())
            mp.setattr(
                fset_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(
                    prefetch_all_data=AsyncMock(return_value=('{"vix": 18}', {"get_vix"}, {"raw": 1}))
                ),
            )
            s1 = await stage._assemble_stage1_prompt_and_prefetch(
                session=db_session, dynamic_system_notes="notes", ctx_lines=[]
            )
            assert s1["is_agentic"] is False and s1["bundled_raw_data"] == {"raw": 1}

            # Fallback branches inside setup
            mp.setattr(
                pa_mod.PromptAssembler,
                "assemble_stage1_system_tuple",
                lambda _self, **_kw: (_ for _ in ()).throw(RuntimeError("pa err")),
            )
            mp.setattr(fset_mod, "_compose", lambda *_a: "COMPOSED SKILLS")
            mp.setattr(lm_mod.LayeredMemoryManager, "get_identity", lambda _self: "SOUL ID")
            mp.setattr(
                fset_mod,
                "get_cache_breakpoint_manager_cls",
                lambda: SimpleNamespace(get_min_cacheable_chars=lambda _m: 5000, CANONICAL_INVARIANT_RULES="RULES"),
            )
            mp.setattr(ur_mod, "get_skills_runtime", lambda: (_ for _ in ()).throw(RuntimeError("sk err")))
            mp.setattr(at_mod, "compute_factor_effectiveness", AsyncMock(side_effect=RuntimeError("fe err")))
            mp.setattr(cw_mod.ChronicleWriter, "get_chronicle_context", AsyncMock(side_effect=RuntimeError("cw err")))
            mem_port_mod.register_memory_store_port_factory(lambda _s: (_ for _ in ()).throw(RuntimeError("mem err")))
            mp.setattr(lm_mod.LayeredMemoryManager, "get_core_memory", AsyncMock(side_effect=RuntimeError("cm err")))
            mp.setattr(
                fset_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(
                    prefetch_all_data=AsyncMock(return_value=('{"vix": 18}', {"get_vix"}))
                ),
            )
            s2 = await stage._assemble_stage1_prompt_and_prefetch(
                session=db_session, dynamic_system_notes="", ctx_lines=[]
            )
            assert "SOUL ID" in s2["system_prompt"] and "RULES" in s2["system_prompt"]

            # Agentic empty user message + compose raises + identity raises + cbm raises + factor no strong/neg + core_mem "" + prefetch str
            stage.settings["analysis"]["agentic"]["enabled"] = True
            stage.settings["agent_architecture"] = {"enable_debate": True}
            mp.setattr(lm_mod.LayeredMemoryManager, "get_core_memory", AsyncMock(return_value=""))
            mp.setattr(pa_mod.PromptAssembler, "assemble_stage1_agentic", lambda _self, **_kw: ("SYS", ""))
            mp.setattr(
                at_mod,
                "compute_factor_effectiveness",
                AsyncMock(
                    return_value={"insufficient_data": False, "total_trades_analyzed": 20, "factor_effectiveness": {}}
                ),
            )
            mp.setattr(
                fset_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(prefetch_all_data=AsyncMock(return_value="STR_PREF")),
            )
            s3 = await stage._assemble_stage1_prompt_and_prefetch(
                session=db_session, dynamic_system_notes="", ctx_lines=[]
            )
            assert s3["actual_user_message"] == fhelp_mod.USER_MESSAGE and s3["prefetched_json"] == "STR_PREF"

            stage.settings["analysis"]["agentic"]["enabled"] = False
            stage.settings["trading"]["caveman_mode"] = False
            mp.setattr(fset_mod, "_compose", lambda *_a: "NO CAVEMAN")
            mp.setattr(lm_mod.LayeredMemoryManager, "get_identity", lambda _self: "")
            mp.setattr(fset_mod, "get_cache_breakpoint_manager_cls", lambda: None)
            mp.setattr(
                ur_mod,
                "get_skills_runtime",
                lambda: SimpleNamespace(load_skill_content=lambda k: "short" if k == "performance_notes" else "y" * 30),
            )
            mp.setattr(
                at_mod,
                "compute_factor_effectiveness",
                AsyncMock(
                    return_value={
                        "insufficient_data": False,
                        "total_trades_analyzed": 20,
                        "factor_effectiveness": {
                            "only_strong": {"assessment": "STRONG_PREDICTOR", "win_rate": 70.0, "total": 10}
                        },
                    }
                ),
            )
            s_nocav = await stage._assemble_stage1_prompt_and_prefetch(
                session=db_session, dynamic_system_notes="", ctx_lines=[]
            )
            assert "NO CAVEMAN" in s_nocav["system_prompt"]

            mp.setattr(
                at_mod,
                "compute_factor_effectiveness",
                AsyncMock(
                    return_value={
                        "insufficient_data": False,
                        "total_trades_analyzed": 20,
                        "factor_effectiveness": {
                            "only_neg": {"assessment": "NEGATIVE_PREDICTOR", "win_rate": 25.0, "total": 8}
                        },
                    }
                ),
            )
            mp.setattr(
                fset_mod,
                "get_cache_breakpoint_manager_cls",
                lambda: SimpleNamespace(get_min_cacheable_chars=lambda _m: 1, CANONICAL_INVARIANT_RULES="RULES"),
            )
            s_neg_only = await stage._assemble_stage1_prompt_and_prefetch(
                session=db_session, dynamic_system_notes="", ctx_lines=[]
            )
            assert "NO CAVEMAN" in s_neg_only["system_prompt"]

            mp.setattr(fset_mod, "_compose", lambda *_a: (_ for _ in ()).throw(RuntimeError("comp err")))
            mp.setattr(
                lm_mod.LayeredMemoryManager, "get_identity", lambda _self: (_ for _ in ()).throw(RuntimeError("id err"))
            )
            mp.setattr(
                fset_mod, "get_cache_breakpoint_manager_cls", lambda: (_ for _ in ()).throw(RuntimeError("cbm err"))
            )
            s4 = await stage._assemble_stage1_prompt_and_prefetch(
                session=db_session, dynamic_system_notes="", ctx_lines=[]
            )
            assert fhelp_mod.MANDATORY_RULES_PREFIX in s4["system_prompt"]

            mp.setattr(fset_mod, "_compose", None)
            s5 = await stage._assemble_stage1_prompt_and_prefetch(
                session=db_session, dynamic_system_notes="", ctx_lines=[]
            )
            assert fset_mod.FALLBACK_SYSTEM_PROMPT in s5["system_prompt"]

        # 2. Escalation triggers & execution branches
        def _mk_brief(bid: int = 1, conf: float = 0.8, sj: str | None = None, md: str = "md") -> SimpleNamespace:
            return SimpleNamespace(
                id=bid,
                confidence=conf,
                structured_json=sj,
                content_markdown=md,
                debate_bull_thesis="",
                debate_bear_thesis="",
                debate_winner="TIE",
                debate_escalation_required=False,
            )

        with monkeypatch.context() as mp:
            mp.setattr(fesc_mod, "get_session", lambda: _scope_for(db_session))
            mp.setattr(fesc_mod, "compute_dynamic_escalation_threshold", AsyncMock(return_value=1))
            mp.setattr(fesc_mod, "get_cost_tracker_cls", lambda: None)

            class _EscDataPort:
                def __init__(
                    self,
                    comp_val: str | None = None,
                    esc_val: str | None = None,
                    esc_id: int = 2,
                    del_err: bool = False,
                ) -> None:
                    self._comp = comp_val
                    self._esc = esc_val
                    self._esc_id = esc_id
                    self._del_err = del_err
                    self.saved: list[tuple[str, str]] = []

                async def get_system_config(self, key: str) -> str | None:
                    if key.startswith("tool_compliance"):
                        return self._comp
                    return self._esc

                async def set_system_config(self, k: str, v: str) -> None:
                    self.saved.append((k, v))

                async def get_latest_fundamental_brief_entity(self) -> Any:
                    return _mk_brief(
                        bid=self._esc_id,
                        conf=0.8,
                        sj=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bearish"}}),
                    )

                async def delete_fundamental_brief_by_id(self, _bid: int) -> None:
                    if self._del_err:
                        raise RuntimeError("del fail")

            class _EscMacroPort:
                def __init__(
                    self, c4: list[dict[str, Any]] | None = None, c6: list[dict[str, Any]] | None = None
                ) -> None:
                    self._c4 = c4 or []
                    self._c6 = c6 or []
                    self._n = 0

                async def get_economic_calendar(self, **_kw: Any) -> list[dict[str, Any]]:
                    self._n += 1
                    return self._c4 if self._n == 1 else self._c6

            # Trigger each condition cleanly
            trigger_cases = [
                (
                    {"escalation_required": True, "winner": "BULL"},
                    {"internally_consistent": True, "counter_thesis_is_substantive": True},
                    _mk_brief(sj="{bad"),
                    None,
                    _EscMacroPort(),
                    " esc",
                ),
                (
                    {"internal_hallucination": True},
                    {"internally_consistent": True, "counter_thesis_is_substantive": True},
                    _mk_brief(sj=None),
                    None,
                    _EscMacroPort(),
                    "md",
                ),
                (
                    {},
                    {"internally_consistent": False, "contradictions_found": ["c1"]},
                    _mk_brief(),
                    None,
                    _EscMacroPort(),
                    "md",
                ),
                (
                    {},
                    {"internally_consistent": True, "counter_thesis_is_substantive": False},
                    _mk_brief(),
                    None,
                    _EscMacroPort(),
                    "md",
                ),
                (
                    {},
                    {"internally_consistent": True, "counter_thesis_is_substantive": True},
                    _mk_brief(md="[SYSTEM FLAG: Brief force-accepted with unresolved errors]"),
                    None,
                    _EscMacroPort(),
                    "md",
                ),
                (
                    {},
                    {"internally_consistent": True, "counter_thesis_is_substantive": True},
                    _mk_brief(
                        sj=json.dumps(
                            {
                                "currency_bias": {
                                    "USD": "neutral",
                                    "EUR": "neutral",
                                    "GBP": "neutral",
                                    "JPY": "neutral",
                                    "AUD": "neutral",
                                }
                            }
                        )
                    ),
                    "{bad-comp",
                    _EscMacroPort(),
                    "md",
                ),
                (
                    {},
                    {"internally_consistent": True, "counter_thesis_is_substantive": True},
                    _mk_brief(),
                    json.dumps({"compliance_rate": 0.95}),
                    _EscMacroPort(),
                    "md",
                ),
                (
                    {},
                    {"internally_consistent": True, "counter_thesis_is_substantive": True},
                    _mk_brief(),
                    json.dumps({"compliance_rate": 0.4}),
                    _EscMacroPort(),
                    "md",
                ),
                (
                    {},
                    {"internally_consistent": True, "counter_thesis_is_substantive": True},
                    _mk_brief(),
                    None,
                    _EscMacroPort(c4=[{"event_name": "CPI"}]),
                    "md",
                ),
                (
                    {},
                    {"internally_consistent": True, "counter_thesis_is_substantive": True},
                    _mk_brief(sj=json.dumps({"currency_bias": {"USD": "bullish"}})),
                    None,
                    _EscMacroPort(c6=[{"event_name": "FOMC"}]),
                    "md",
                ),
                (
                    {},
                    {"internally_consistent": True, "counter_thesis_is_substantive": True},
                    _mk_brief(
                        sj=json.dumps(
                            {"priced_in_assessment": {}, "currency_confidence": {"USD": 0.2, "EUR": 0.2, "GBP": 0.2}}
                        )
                    ),
                    None,
                    _EscMacroPort(),
                    "md",
                ),
            ]
            esc_cfg = {"fundamental_model_escalation": "opus", "fundamental_escalation_threshold": 0.6}
            for deb_out, ver_out, b_in, comp_s, m_port, _ in trigger_cases:
                d_port = _EscDataPort(comp_val=comp_s, esc_val="1")
                ana_repo_mod.register_analysis_data_port_factory(lambda _s, _dp=d_port: _dp)
                b_res, _, is_esc = await stage._maybe_escalate_brief(
                    session=db_session,
                    brief=b_in,
                    result={"success": True},
                    analysis_cfg=esc_cfg,
                    _debate_outcome=deb_out,
                    verifier_result=ver_out,
                    data_port=d_port,
                    macro_port=m_port,
                    system_prompt="sys",
                    actual_user_message="usr",
                    tools_to_use=[],
                    prefetch_satisfied_tools=set(),
                    weekend_btc_only_mode=False,
                    stage1_max_turns=5,
                    start_time=now,
                )
                assert is_esc is False and b_res is b_in

            # Contamination borderline triggers escalation (without degraded flag), force_bypass_budget, cost_tracker paused, cross_client agree/disagree/None/err
            stage.settings["llm"] = {"task_roles": {"stage1_escalation": {"fallback_1": "alt-model"}}}
            from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard

            mp.setattr(BriefContaminationGuard, "validate_brief_integrity", AsyncMock(return_value=(True, [], 0.35)))
            mp.setattr(
                fs_mod,
                "get_client_for_task",
                lambda *_a, **_kw: SimpleNamespace(run_agent=AsyncMock(return_value={"success": True})),
            )
            mp.setattr(fesc_mod, "create_client", lambda *_a, **_kw: None)
            dp_clean_esc = _EscDataPort(esc_val="0", esc_id=8)
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: dp_clean_esc)
            _, _, is_esc_contam = await stage._maybe_escalate_brief(
                session=db_session,
                brief=_mk_brief(bid=1, conf=0.8, sj=json.dumps({"priced_in_assessment": {}})),
                result={"success": True},
                analysis_cfg=esc_cfg,
                _debate_outcome={},
                verifier_result={"internally_consistent": True, "counter_thesis_is_substantive": True},
                data_port=dp_clean_esc,
                macro_port=_EscMacroPort(),
                system_prompt="sys",
                actual_user_message="usr",
                tools_to_use=[],
                prefetch_satisfied_tools=set(),
                weekend_btc_only_mode=False,
                stage1_max_turns=5,
                start_time=now,
            )
            assert is_esc_contam is True

            mp.setattr(
                fesc_mod,
                "get_cost_tracker_cls",
                lambda: SimpleNamespace(is_budget_paused=AsyncMock(return_value=True)),
            )
            esc_agent_ok = AsyncMock(return_value={"success": True, "tool_calls_made": 1, "turns": 1})
            cross_disagree = SimpleNamespace(
                classify_json=AsyncMock(
                    return_value={
                        "currency_bias": {"USD": "bearish", "EUR": "bullish"},
                        "confidence": 0.7,
                        "one_line_reasoning": "x",
                    }
                )
            )
            mp.setattr(fs_mod, "get_client_for_task", lambda *_a, **_kw: SimpleNamespace(run_agent=esc_agent_ok))
            mp.setattr(fesc_mod, "create_client", lambda *_a, **_kw: cross_disagree)
            dp_full = _EscDataPort(esc_val="1", esc_id=9, del_err=True)
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: dp_full)
            b_deg = _mk_brief(
                bid=1,
                conf=0.8,
                sj=json.dumps({"_data_quality_degraded": True, "priced_in_assessment": {}}),
            )
            b_out, _, is_esc = await stage._maybe_escalate_brief(
                session=db_session,
                brief=b_deg,
                result={"success": True},
                analysis_cfg=esc_cfg,
                _debate_outcome={},
                verifier_result={"internally_consistent": True, "counter_thesis_is_substantive": True},
                data_port=dp_full,
                macro_port=_EscMacroPort(),
                system_prompt="sys",
                actual_user_message="usr",
                tools_to_use=[],
                prefetch_satisfied_tools=set(),
                weekend_btc_only_mode=True,
                stage1_max_turns=5,
                start_time=now,
            )
            assert is_esc is True and b_out.confidence <= 0.65 and dp_full.saved

            # Escalation without cross_check_model -> uses stage1_shadow_check (agree vs error), plus empty sj no-esc
            stage.settings["llm"] = {"task_roles": {}}
            dp_agree = _EscDataPort(esc_val="0", esc_id=12)
            ana_repo_mod.register_analysis_data_port_factory(lambda _s: dp_agree)
            mp.setattr(
                fs_mod,
                "get_client_for_task",
                lambda role, _cfg: (
                    SimpleNamespace(
                        classify_json=AsyncMock(
                            return_value={
                                "currency_bias": {"USD": "bullish", "EUR": "bearish"},
                                "confidence": 0.8,
                                "one_line_reasoning": "ok",
                            }
                        )
                    )
                    if role == "stage1_shadow_check"
                    else SimpleNamespace(run_agent=AsyncMock(return_value={"success": True}))
                ),
            )
            _, _, esc_agree = await stage._maybe_escalate_brief(
                session=db_session,
                brief=_mk_brief(bid=1, conf=0.3, sj=json.dumps({"priced_in_assessment": {}})),
                result={"success": True},
                analysis_cfg=esc_cfg,
                _debate_outcome={},
                verifier_result={"internally_consistent": True, "counter_thesis_is_substantive": True},
                data_port=dp_agree,
                macro_port=None,
                system_prompt="sys",
                actual_user_message="usr",
                tools_to_use=[],
                prefetch_satisfied_tools=set(),
                weekend_btc_only_mode=False,
                stage1_max_turns=5,
                start_time=now,
            )
            assert esc_agree is True

            mp.setattr(
                fs_mod,
                "get_client_for_task",
                lambda role, _cfg: (
                    SimpleNamespace(classify_json=AsyncMock(side_effect=RuntimeError("cross err")))
                    if role == "stage1_shadow_check"
                    else SimpleNamespace(run_agent=AsyncMock(return_value={"success": True}))
                ),
            )
            _, _, esc_cross_err = await stage._maybe_escalate_brief(
                session=db_session,
                brief=_mk_brief(bid=None, conf=0.3, sj=json.dumps({"priced_in_assessment": {}})),
                result={"success": True},
                analysis_cfg=esc_cfg,
                _debate_outcome={},
                verifier_result={"internally_consistent": True, "counter_thesis_is_substantive": True},
                data_port=_EscDataPort(esc_val="0", esc_id=14),
                macro_port=None,
                system_prompt="sys",
                actual_user_message="usr",
                tools_to_use=[],
                prefetch_satisfied_tools=set(),
                weekend_btc_only_mode=False,
                stage1_max_turns=5,
                start_time=now,
            )
            assert esc_cross_err is True

            mp.setattr(
                fs_mod,
                "get_client_for_task",
                lambda role, _cfg: (
                    None
                    if role == "stage1_shadow_check"
                    else SimpleNamespace(run_agent=AsyncMock(return_value={"success": True}))
                ),
            )
            _, _, esc_none_dp = await stage._maybe_escalate_brief(
                session=db_session,
                brief=_mk_brief(bid=1, conf=0.3, sj=json.dumps({"priced_in_assessment": {}})),
                result={"success": True},
                analysis_cfg=esc_cfg,
                _debate_outcome={},
                verifier_result={"internally_consistent": True, "counter_thesis_is_substantive": True},
                data_port=None,
                macro_port=None,
                system_prompt="sys",
                actual_user_message="usr",
                tools_to_use=[],
                prefetch_satisfied_tools=set(),
                weekend_btc_only_mode=False,
                stage1_max_turns=5,
                start_time=now,
            )
            assert esc_none_dp is True

            mp.setattr(
                fs_mod,
                "get_client_for_task",
                lambda *_a, **_kw: SimpleNamespace(run_agent=AsyncMock(return_value={"success": False})),
            )
            _, _, esc_fail = await stage._maybe_escalate_brief(
                session=db_session,
                brief=_mk_brief(bid=1, conf=0.3, sj=json.dumps({"priced_in_assessment": {}})),
                result={"success": True},
                analysis_cfg=esc_cfg,
                _debate_outcome={},
                verifier_result={"internally_consistent": True, "counter_thesis_is_substantive": True},
                data_port=_EscDataPort(),
                macro_port=None,
                system_prompt="sys",
                actual_user_message="usr",
                tools_to_use=[],
                prefetch_satisfied_tools=set(),
                weekend_btc_only_mode=False,
                stage1_max_turns=5,
                start_time=now,
            )
            assert esc_fail is False

            mp.setattr(
                fs_mod,
                "get_client_for_task",
                lambda *_a, **_kw: SimpleNamespace(run_agent=AsyncMock(side_effect=RuntimeError("esc crash"))),
            )
            _, _, esc_err = await stage._maybe_escalate_brief(
                session=db_session,
                brief=_mk_brief(bid=1, conf=0.3, sj=json.dumps({"priced_in_assessment": {}})),
                result={"success": True},
                analysis_cfg=esc_cfg,
                _debate_outcome={},
                verifier_result={"internally_consistent": True, "counter_thesis_is_substantive": True},
                data_port=_EscDataPort(),
                macro_port=None,
                system_prompt="sys",
                actual_user_message="usr",
                tools_to_use=[],
                prefetch_satisfied_tools=set(),
                weekend_btc_only_mode=False,
                stage1_max_turns=5,
                start_time=now,
            )
            assert esc_err is False

            # Contamination check raises + clean no-escalation return (with and without structured_json)
            mp.setattr(
                BriefContaminationGuard, "validate_brief_integrity", AsyncMock(side_effect=RuntimeError("guard err"))
            )
            _, _, no_esc_empty = await stage._maybe_escalate_brief(
                session=db_session,
                brief=_mk_brief(bid=1, conf=0.9, sj=""),
                result={"success": True},
                analysis_cfg={"fundamental_model_escalation": "opus", "fundamental_escalation_threshold": 0.5},
                _debate_outcome={},
                verifier_result={"internally_consistent": True, "counter_thesis_is_substantive": True},
                data_port=_EscDataPort(),
                macro_port=None,
                system_prompt="sys",
                actual_user_message="usr",
                tools_to_use=[],
                prefetch_satisfied_tools=set(),
                weekend_btc_only_mode=False,
                stage1_max_turns=5,
                start_time=now,
            )
            assert no_esc_empty is False
            _, _, no_esc = await stage._maybe_escalate_brief(
                session=db_session,
                brief=_mk_brief(
                    bid=1, conf=0.9, sj=json.dumps({"priced_in_assessment": {}, "currency_confidence": {"USD": 0.9}})
                ),
                result={"success": True},
                analysis_cfg={"fundamental_model_escalation": "opus", "fundamental_escalation_threshold": 0.5},
                _debate_outcome={},
                verifier_result={"internally_consistent": True, "counter_thesis_is_substantive": True},
                data_port=_EscDataPort(),
                macro_port=None,
                system_prompt="sys",
                actual_user_message="usr",
                tools_to_use=[],
                prefetch_satisfied_tools=set(),
                weekend_btc_only_mode=False,
                stage1_max_turns=5,
                start_time=now,
            )
            assert no_esc is False

        # 3. Finalize: low-conf shadow None client & non-None client, disagree(non-empty & empty md)/err, high-conf shadow disagree/err,
        # brief_id None -> fallback ok/None, floor bad json, EventStore None/err, emit_analysis_event err
        stage.settings = {
            "analysis": {"enable_fallback_brief": True},
            "trading": {"stage1_self_consistency_enabled": True},
        }
        with monkeypatch.context() as mp:
            mp.setattr(fs_mod, "get_client_for_task", lambda *_a, **_kw: None)
            stage.client = SimpleNamespace(
                model="m",
                classify_json=AsyncMock(return_value=None),
            )
            b_low = _mk_brief(
                bid=1, conf=0.4, sj=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bearish"}}), md=""
            )
            mp.setattr(stage, "_run_macro_debate", AsyncMock(return_value={"ran": True}))
            mp.setattr(ffin_mod, "get_trading_event_store_cls", lambda: None)
            r_low_ok = await stage._finalize_stage1_brief(
                session=db_session,
                brief=b_low,
                result={"success": True, "tool_calls_made": 1, "turns": 1},
                analysis_cfg={},
                data_port=None,
                system_prompt="s",
                actual_user_message="u",
                bundled_raw_data=None,
                prefetched_json="{}",
                weekend_btc_only_mode=False,
                _debate_outcome={"ran": True},
                start_time=now,
                escalated=False,
            )
            assert r_low_ok["brief_id"] == 1

            # Low conf with non-None shadow_client + non-empty md disagree
            non_none_shadow = SimpleNamespace(
                model="shadow-m",
                classify_json=AsyncMock(
                    return_value={"currency_bias": {"USD": "bearish", "EUR": "bullish"}, "confidence": 0.4}
                ),
            )
            mp.setattr(fs_mod, "get_client_for_task", lambda *_a, **_kw: non_none_shadow)
            b_low_dis = _mk_brief(
                bid=2, conf=0.4, sj=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bearish"}}), md="initial md"
            )
            await stage._finalize_stage1_brief(
                session=db_session,
                brief=b_low_dis,
                result={"success": True, "tool_calls_made": 1, "turns": 1},
                analysis_cfg={},
                data_port=None,
                system_prompt="s",
                actual_user_message="u",
                bundled_raw_data=None,
                prefetched_json="{}",
                weekend_btc_only_mode=False,
                _debate_outcome={"ran": True},
                start_time=now,
                escalated=False,
            )
            assert b_low_dis.confidence <= 0.60 and "SELF-CONSISTENCY NOTE" in b_low_dis.content_markdown

            # Low conf shadow agree (<2 diffs) + empty md disagree
            stage.client = SimpleNamespace(
                model="m",
                classify_json=AsyncMock(return_value={"currency_bias": {"USD": "bullish"}, "confidence": 0.8}),
            )
            mp.setattr(fs_mod, "get_client_for_task", lambda *_a, **_kw: None)
            await stage._finalize_stage1_brief(
                session=db_session,
                brief=_mk_brief(bid=21, conf=0.4, sj=json.dumps({"currency_bias": {"USD": "bullish"}}), md=""),
                result={"success": True, "tool_calls_made": 1, "turns": 1},
                analysis_cfg={},
                data_port=None,
                system_prompt="s",
                actual_user_message="u",
                bundled_raw_data=None,
                prefetched_json="{}",
                weekend_btc_only_mode=False,
                _debate_outcome={"ran": True},
                start_time=now,
                escalated=False,
            )
            mp.setattr(fs_mod, "get_client_for_task", lambda *_a, **_kw: non_none_shadow)
            b_low_empty_md = _mk_brief(
                bid=22, conf=0.4, sj=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bearish"}}), md=""
            )
            await stage._finalize_stage1_brief(
                session=db_session,
                brief=b_low_empty_md,
                result={"success": True, "tool_calls_made": 1, "turns": 1},
                analysis_cfg={},
                data_port=None,
                system_prompt="s",
                actual_user_message="u",
                bundled_raw_data=None,
                prefetched_json="{}",
                weekend_btc_only_mode=False,
                _debate_outcome={"ran": True},
                start_time=now,
                escalated=False,
            )
            assert b_low_empty_md.confidence <= 0.60

            # High conf shadow disagree & agree & None + event_store emit err + emit_analysis_event err
            b_high = _mk_brief(
                bid=3, conf=0.85, sj=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bearish"}}), md="md"
            )
            mp.setattr(
                ffin_mod,
                "get_trading_event_store_cls",
                lambda: SimpleNamespace(emit=AsyncMock(side_effect=RuntimeError("es err"))),
            )
            mp.setattr(
                ev_bcast_mod, "emit_analysis_event", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ev err"))
            )
            await stage._finalize_stage1_brief(
                session=db_session,
                brief=b_high,
                result={"success": True, "tool_calls_made": 1, "turns": 1},
                analysis_cfg={},
                data_port=None,
                system_prompt="s",
                actual_user_message="u",
                bundled_raw_data=None,
                prefetched_json="{}",
                weekend_btc_only_mode=False,
                _debate_outcome={"ran": True},
                start_time=now,
                escalated=False,
            )
            assert b_high.confidence <= 0.70

            agree_shadow = SimpleNamespace(
                model="shadow-m",
                classify_json=AsyncMock(return_value={"currency_bias": {"USD": "bullish", "EUR": "bearish"}}),
            )
            mp.setattr(fs_mod, "get_client_for_task", lambda *_a, **_kw: agree_shadow)
            await stage._finalize_stage1_brief(
                session=db_session,
                brief=_mk_brief(
                    bid=31, conf=0.85, sj=json.dumps({"currency_bias": {"USD": "bullish", "EUR": "bearish"}}), md="md"
                ),
                result={"success": True, "tool_calls_made": 1, "turns": 1},
                analysis_cfg={},
                data_port=None,
                system_prompt="s",
                actual_user_message="u",
                bundled_raw_data=None,
                prefetched_json="{}",
                weekend_btc_only_mode=False,
                _debate_outcome={"ran": True},
                start_time=now,
                escalated=False,
            )
            mp.setattr(fs_mod, "get_client_for_task", lambda *_a, **_kw: None)
            await stage._finalize_stage1_brief(
                session=db_session,
                brief=_mk_brief(bid=32, conf=0.85, sj=json.dumps({"currency_bias": {"USD": "bullish"}}), md="md"),
                result={"success": True, "tool_calls_made": 1, "turns": 1},
                analysis_cfg={},
                data_port=None,
                system_prompt="s",
                actual_user_message="u",
                bundled_raw_data=None,
                prefetched_json="{}",
                weekend_btc_only_mode=False,
                _debate_outcome={"ran": True},
                start_time=now,
                escalated=False,
            )

            # Low conf shadow raise + bad structured_json on floor
            stage.client = SimpleNamespace(model="m", classify_json=AsyncMock(side_effect=RuntimeError("sc fail")))
            b_floor_bad = _mk_brief(bid=4, conf=0.2, sj="{bad", md="md")
            await stage._finalize_stage1_brief(
                session=db_session,
                brief=b_floor_bad,
                result={"success": True, "tool_calls_made": 1, "turns": 1},
                analysis_cfg={},
                data_port=None,
                system_prompt="s",
                actual_user_message="u",
                bundled_raw_data=None,
                prefetched_json="{}",
                weekend_btc_only_mode=False,
                _debate_outcome={},
                start_time=now,
                escalated=False,
            )
            assert b_floor_bad.confidence == 0.50

            # brief_id None -> enable_fallback_brief returning fallback brief & returning None
            mp.setattr(stage, "_generate_deterministic_fallback_brief", AsyncMock(return_value=_mk_brief(bid=88)))
            r_fb_ok = await stage._finalize_stage1_brief(
                session=db_session,
                brief=None,
                result={"success": True, "tool_calls_made": 0, "turns": 0},
                analysis_cfg={},
                data_port=None,
                system_prompt="s",
                actual_user_message="u",
                bundled_raw_data=None,
                prefetched_json="{}",
                weekend_btc_only_mode=False,
                _debate_outcome={},
                start_time=now,
                escalated=False,
            )
            assert r_fb_ok["brief_id"] == 88 and r_fb_ok["is_deterministic_fallback"] is True

            mp.setattr(stage, "_generate_deterministic_fallback_brief", AsyncMock(return_value=None))
            r_fb_none = await stage._finalize_stage1_brief(
                session=db_session,
                brief=None,
                result={"success": True, "tool_calls_made": 0, "turns": 0},
                analysis_cfg={},
                data_port=None,
                system_prompt="s",
                actual_user_message="u",
                bundled_raw_data=None,
                prefetched_json="{}",
                weekend_btc_only_mode=False,
                _debate_outcome={},
                start_time=now,
                escalated=False,
            )
            assert r_fb_none["success"] is False

        # 4. FundamentalStage.__init__ without set_thinking_budget + FundamentalStage.run branches
        with monkeypatch.context() as mp:
            mp.setattr(
                fs_mod, "get_client_for_task", lambda _r, _cfg=None: SimpleNamespace(model="m", thinking_budget=4000)
            )
            mp.setattr(
                fs_mod, "get_quantized_thinking_allocator_cls", lambda: SimpleNamespace(quantize=lambda x: x + 100)
            )
            st_init = FundamentalStage({})
            assert st_init.client.thinking_budget == 4100

            # Full run paths: emit err, streak alert, breaker err, sticky err, ceiling empty, truncate err,
            # user_market_intel string symbols + full_content, partial prefetch tools, max_retries=0, retry on transient error/exception,
            # billing consent callback -> fallback_result succeeds / fails, prefetch tuple/str/err when fallback, brief None post-run -> fallback
            class _RunAnaPort:
                def __init__(self, brief_ent: Any = None) -> None:
                    self._brief_ent = brief_ent

                async def get_system_config(self, _k: str) -> str | None:
                    return json.dumps(["Keep fresh bias"])

                async def get_latest_fundamental_brief_entity(self, **_kw: Any) -> Any:
                    return self._brief_ent

                async def create_fundamental_brief(self, payload: dict[str, Any]) -> dict[str, Any]:
                    return {"id": 333, **payload}

            ana_repo_mod.register_analysis_data_port_factory(lambda _s: _RunAnaPort(None))
            mem_port_mod.register_memory_store_port_factory(lambda _s: None)
            mp.setattr(
                ev_bcast_mod, "emit_analysis_event", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ev fail"))
            )
            mp.setattr(
                fs_mod,
                "get_data_feed_circuit_breaker",
                lambda: SimpleNamespace(is_tripped=lambda: True, get_tripped_feeds=lambda: {"dxy": "stale"}),
            )
            from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard

            mp.setattr(
                BriefContaminationGuard, "get_sticky_currencies", AsyncMock(side_effect=RuntimeError("sticky fail"))
            )
            mp.setattr(fs_mod, "get_currency_confidence_ceiling", AsyncMock(return_value={"USD": 0.75}))
            mp.setattr(
                fs_mod, "truncate_to_budget", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("trunc fail"))
            )

            st_run = FundamentalStage.__new__(FundamentalStage)
            st_run.settings = {
                "analysis": {
                    "agentic": {"enabled": False},
                    "enable_fallback_brief": False,
                    "fundamental_max_retries": 0,
                    "fundamental_retry_base_delay": 0,
                },
                "llm": {"task_roles": {"stage1_fundamental": {"billing_fallback": "fb-m"}}},
            }
            st_run.client = SimpleNamespace(model="primary-m")
            st_run.consent_callback = AsyncMock(return_value=True)
            st_run.is_fallback_always_approved = None
            mp.setattr(
                st_run,
                "_assemble_stage1_prompt_and_prefetch",
                AsyncMock(
                    return_value={
                        "actual_user_message": "u",
                        "system_prompt": "s",
                        "effective_system_prompt": "s",
                        "is_agentic": False,
                        "extra_context": "ctx",
                        "prefetched_json": {"dxy": 100},
                        "prefetch_satisfied_tools": {"get_vix"},
                        "bundled_raw_data": None,
                    }
                ),
            )
            # max_retries=0 + enable_fallback_brief=False -> returns failure dict
            r_no_try = await st_run.run(
                db_session,
                user_market_intel=[
                    {
                        "id": 1,
                        "intel_type": "macro",
                        "title": "T",
                        "summary": "S",
                        "affected_symbols": "EURUSD",
                        "full_content": "Full body",
                    }
                ],
            )
            assert r_no_try is not None and r_no_try["success"] is False
            await st_run._log(db_session, "no mem port")

            # Now test ceiling error + breaker error + transient error + exception retry + billing fallback success + post-run brief None -> fallback
            mp.setattr(fs_mod, "get_data_feed_circuit_breaker", lambda: (_ for _ in ()).throw(RuntimeError("brk fail")))
            mp.setattr(fs_mod, "get_currency_confidence_ceiling", AsyncMock(side_effect=RuntimeError("ceil err")))
            st_run.settings["analysis"]["fundamental_max_retries"] = 2
            st_run.settings["analysis"]["enable_fallback_brief"] = True
            attempts = {"n": 0}

            async def _flaky_run(**_kw: Any) -> dict[str, Any]:
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise TimeoutError("timeout transient")
                return {"success": False, "is_billing_error": True, "error": "rate_limit billing"}

            st_run.client = SimpleNamespace(model="primary-m", run_agent=_flaky_run)
            mp.setattr(
                fs_mod,
                "get_client_for_task",
                lambda _r, _cfg=None: SimpleNamespace(
                    model="fb-m",
                    run_agent_from_messages=AsyncMock(return_value={"success": True, "tool_calls_made": 1, "turns": 1}),
                ),
            )
            mp.setattr(
                st_run,
                "_assemble_stage1_prompt_and_prefetch",
                AsyncMock(
                    return_value={
                        "actual_user_message": "u",
                        "system_prompt": "s",
                        "effective_system_prompt": "s",
                        "is_agentic": False,
                        "extra_context": "ctx",
                        "prefetched_json": "",
                        "prefetch_satisfied_tools": set(),
                        "bundled_raw_data": None,
                    }
                ),
            )
            mp.setattr(
                fs_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(prefetch_all_data=AsyncMock(return_value="STR_FB")),
            )
            mp.setattr(st_run, "_run_stage1_debate_and_verifier", AsyncMock(return_value=(_mk_brief(bid=333), {}, {})))
            mp.setattr(
                st_run, "_maybe_escalate_brief", AsyncMock(return_value=(_mk_brief(bid=333), {"success": True}, False))
            )
            mp.setattr(st_run, "_finalize_stage1_brief", AsyncMock(return_value={"success": True, "brief_id": 333}))
            r_bil = await st_run.run(db_session)
            assert r_bil == {"success": True, "brief_id": 333}

            # _run_stage1_debate_and_verifier: unjustified_confidence cap (with & without structured_json) + verifier exception
            mp.setattr(stage, "_run_macro_debate", AsyncMock(return_value={"ran": True}))
            mp.setattr(
                fs_mod,
                "verify_fundamental_brief",
                AsyncMock(return_value={"unjustified_confidence": True, "recommended_confidence_cap": 0.6}),
            )
            b_ver1 = _mk_brief(bid=40, conf=0.9, sj=json.dumps({"currency_bias": {"USD": "bullish"}}))
            await stage._run_stage1_debate_and_verifier(
                session=db_session,
                brief=b_ver1,
                result={"success": True},
                analysis_cfg={},
                data_port=None,
                prefetched_json="",
                weekend_btc_only_mode=False,
            )
            assert b_ver1.confidence == 0.6
            b_ver2 = _mk_brief(bid=41, conf=None, sj="")
            await stage._run_stage1_debate_and_verifier(
                session=db_session,
                brief=b_ver2,
                result={"success": True},
                analysis_cfg={},
                data_port=None,
                prefetched_json="",
                weekend_btc_only_mode=False,
            )
            assert b_ver2.confidence == 0.6
            mp.setattr(fs_mod, "verify_fundamental_brief", AsyncMock(side_effect=RuntimeError("ver boom")))
            _, _, ver_err = await stage._run_stage1_debate_and_verifier(
                session=db_session,
                brief=b_ver2,
                result={"success": True},
                analysis_cfg={},
                data_port=None,
                prefetched_json="",
                weekend_btc_only_mode=False,
            )
            assert ver_err == {}

            # Fallback prefetch tuple/non-empty + consent None/False + no fallback approved + billing fallback str prefetch
            st_run.consent_callback = None
            st_run.is_fallback_always_approved = None
            st_run.client = SimpleNamespace(
                model="primary-m",
                run_agent=AsyncMock(return_value={"success": False, "is_billing_error": True, "error": "fatal"}),
            )
            mp.setattr(
                fs_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(prefetch_all_data=AsyncMock(return_value="STR_DIRECT")),
            )
            mp.setattr(st_run, "_generate_deterministic_fallback_brief", AsyncMock(return_value=None))
            assert (await st_run.run(db_session))["success"] is False
            mp.setattr(
                fs_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(prefetch_all_data=AsyncMock(return_value=123)),
            )
            assert (await st_run.run(db_session))["success"] is False

            st_run.consent_callback = AsyncMock(return_value=False)
            mp.setattr(
                st_run,
                "_assemble_stage1_prompt_and_prefetch",
                AsyncMock(
                    return_value={
                        "actual_user_message": "u",
                        "system_prompt": "s",
                        "effective_system_prompt": "s",
                        "is_agentic": False,
                        "extra_context": "ctx",
                        "prefetched_json": '{"vix": 18}',
                        "prefetch_satisfied_tools": set(),
                        "bundled_raw_data": None,
                    }
                ),
            )
            assert (await st_run.run(db_session))["success"] is False

            # context_messages non-empty + billing fallback fails + prefetch_all_data tuple
            st_run.is_fallback_always_approved = lambda: True
            st_run.client = SimpleNamespace(
                model="primary-m",
                run_agent=AsyncMock(
                    return_value={
                        "success": False,
                        "is_billing_error": True,
                        "error": "fatal",
                        "context_messages": [{"role": "user", "content": "prev"}],
                    }
                ),
            )
            mp.setattr(
                fs_mod,
                "get_client_for_task",
                lambda _r, _cfg=None: SimpleNamespace(
                    model="fb-m",
                    run_agent_from_messages=AsyncMock(return_value={"success": False, "error": "fb fail"}),
                ),
            )
            mp.setattr(
                st_run,
                "_assemble_stage1_prompt_and_prefetch",
                AsyncMock(
                    return_value={
                        "actual_user_message": "u",
                        "system_prompt": "s",
                        "effective_system_prompt": "s",
                        "is_agentic": False,
                        "extra_context": "ctx",
                        "prefetched_json": "",
                        "prefetch_satisfied_tools": set(),
                        "bundled_raw_data": None,
                    }
                ),
            )
            mp.setattr(
                fs_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(
                    prefetch_all_data=AsyncMock(return_value=('{"vix": 18}', {"get_vix"}))
                ),
            )
            assert (await st_run.run(db_session))["success"] is False

            # Fallback prefetch error + empty streak/high ceiling
            ana_repo_mod.register_analysis_data_port_factory(
                lambda _s: SimpleNamespace(
                    get_system_config=AsyncMock(return_value="[]"),
                    get_latest_fundamental_brief_entity=AsyncMock(return_value=None),
                )
            )
            mp.setattr(fs_mod, "get_currency_confidence_ceiling", AsyncMock(return_value={"USD": 0.95}))
            mp.setattr(
                fs_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(prefetch_all_data=AsyncMock(side_effect=RuntimeError("pf err"))),
            )
            mp.setattr(st_run, "_generate_deterministic_fallback_brief", AsyncMock(return_value=None))
            r_fail_all = await st_run.run(db_session)
            assert r_fail_all is not None and r_fail_all["success"] is False

            # Post-success brief None with enable_fallback_brief=True: non-empty prefetched_json, non-str/non-tuple fallback, err fallback
            st_run.client = SimpleNamespace(
                model="primary-m",
                run_agent=AsyncMock(side_effect=lambda **_kw: {"success": True, "tool_calls_made": 1, "turns": 1}),
            )
            mp.setattr(st_run, "_generate_deterministic_fallback_brief", AsyncMock(return_value=None))
            mp.setattr(
                fs_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(prefetch_all_data=AsyncMock(return_value=123)),
            )
            r_post_none = await st_run.run(db_session)
            assert r_post_none == {"success": True, "brief_id": 333}
            mp.setattr(
                fs_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(prefetch_all_data=AsyncMock(return_value=("STR_POST", set()))),
            )
            assert (await st_run.run(db_session)) == {"success": True, "brief_id": 333}

            mp.setattr(
                fs_mod,
                "Stage1DataBundler",
                lambda _s, _cfg: SimpleNamespace(prefetch_all_data=AsyncMock(side_effect=RuntimeError("post pf err"))),
            )
            mp.setattr(st_run, "_generate_deterministic_fallback_brief", AsyncMock(return_value=_mk_brief(bid=333)))
            assert (await st_run.run(db_session))["brief_id"] == 333

            fb_called = AsyncMock(return_value=_mk_brief(bid=333))
            mp.setattr(st_run, "_generate_deterministic_fallback_brief", fb_called)
            mp.setattr(
                st_run,
                "_assemble_stage1_prompt_and_prefetch",
                AsyncMock(
                    return_value={
                        "actual_user_message": "u",
                        "system_prompt": "s",
                        "effective_system_prompt": "s",
                        "is_agentic": False,
                        "extra_context": "ctx",
                        "prefetched_json": '{"vix": 21}',
                        "prefetch_satisfied_tools": set(),
                        "bundled_raw_data": None,
                    }
                ),
            )
            assert (await st_run.run(db_session))["brief_id"] == 333
            assert fb_called.await_count == 1

            # Non-transient exception re-raises
            st_run.client = SimpleNamespace(
                model="primary-m", run_agent=AsyncMock(side_effect=ValueError("non-transient"))
            )
            with pytest.raises(ValueError, match="non-transient"):
                await st_run.run(db_session)

            # enable_fallback_brief=False when brief None post-success
            st_run.settings["analysis"]["enable_fallback_brief"] = False
            st_run.client = SimpleNamespace(
                model="primary-m", run_agent=AsyncMock(return_value={"success": True, "tool_calls_made": 1, "turns": 1})
            )
            r_no_fb = await st_run.run(db_session)
            assert r_no_fb == {"success": True, "brief_id": 333}
    finally:
        clock.reset_to_system_time()
        _restore_ports()


def test_build_verified_empirical_anchors_and_checklist_placeholder_hygiene() -> None:
    """Verify verified empirical anchor formatting covers live tool payload shapes and eliminates fake 4.25% examples."""
    from monika.application.analysis.stages.fundamental_stage_helpers import (
        USER_MESSAGE,
        build_verified_empirical_anchors,
    )

    assert "4.25" not in USER_MESSAGE
    assert "2026-08-22" not in USER_MESSAGE
    assert "cot_currency" in USER_MESSAGE

    assert build_verified_empirical_anchors(None) == ""
    assert build_verified_empirical_anchors({}) == ""
    assert build_verified_empirical_anchors({"dxy": {}, "vix": {"latest": {"close": True}}, "cot_signals": {}}) == ""

    # Trend-only DXY + flat FedWatch + direct COT map
    flat_block = build_verified_empirical_anchors(
        {
            "dxy": {"trend_5d": "strengthening"},
            "fedwatch": {"meetings": [{"probabilities": {"HOLD": 62.5}}]},
            "cot_signals": {"099741": {"leveraged_long_pct": 40.8}},
        }
    )
    assert "trend_5d=strengthening" in flat_block
    assert "fedwatch_dominant_pct=62.5" in flat_block
    assert "EUR(099741)=40.8%" in flat_block

    # Full live tool shapes (nested fedwatch + wrapped cot_signals + treasury_yields + vix + dxy)
    full_block = build_verified_empirical_anchors(
        {
            "dxy": {"trend_5d": "strengthening", "latest": {"close": 104.9114}},
            "vix": {"latest": {"close": 20.260000228}},
            "treasury_yields": {"yields_by_tenor": {"10Y": [{"yield_pct": 5.07}]}},
            "fedwatch": {
                "meetings": [
                    {
                        "probabilities": {
                            "probabilities": {
                                "HIKE": {"probability": 96.9, "action": "HIKE 25 bps"},
                                "BAD": {"probability": "n/a"},
                            }
                        }
                    }
                ]
            },
            "cot_signals": {
                "status": "success",
                "cot_signals": {
                    "099741": {"leveraged_long_pct": 40.8},
                    "088691": {"leveraged_long_pct": 84.7},
                },
            },
        }
    )
    assert "[VERIFIED EMPIRICAL ANCHORS" in full_block
    assert "close=104.911" in full_block
    assert "vix_close=20.26" in full_block
    assert "treasury_10y_yield_pct=5.07" in full_block
    assert "fedwatch_dominant_pct=96.9" in full_block
    assert "XAU(088691)=84.7%" in full_block

    # Edge: empty probabilities, non-dict probabilities & non-numeric 10Y yield
    assert (
        build_verified_empirical_anchors(
            {
                "treasury_yields": {"yields_by_tenor": {"10Y": [{"yield_pct": None}]}},
                "fedwatch": {"meetings": [{"probabilities": {"X": {"probability": None}}}]},
            }
        )
        == ""
    )
    assert build_verified_empirical_anchors({"fedwatch": {"meetings": [{"probabilities": None}]}}) == ""


@pytest.mark.asyncio
async def test_fundamental_stage_agentic_injects_anchors_and_caps_turns_by_role(db_session, monkeypatch) -> None:
    """Verify agentic Stage 1 injects [VERIFIED EMPIRICAL ANCHORS], bottom priced_in/sticky checklist, and respects role max_tool_turns."""
    from monika.application.analysis.stages.fundamental_stage import FundamentalStage
    from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard

    captured: dict[str, object] = {}

    async def _fake_run_agent(**kwargs):
        captured.update(kwargs)
        return {"success": True, "tool_calls_made": 1, "turns": 1}

    settings = {
        "analysis": {"agentic": {"enabled": True, "max_turns": 30}, "enable_fallback_brief": False},
        "llm": {"task_roles": {"stage1_fundamental": {"max_tool_turns": 5}}},
    }
    stage = FundamentalStage(settings=settings)
    stage.client = SimpleNamespace(model="m", run_agent=AsyncMock(side_effect=_fake_run_agent))
    monkeypatch.setattr(
        stage,
        "_assemble_stage1_prompt_and_prefetch",
        AsyncMock(
            return_value={
                "actual_user_message": "base",
                "system_prompt": "sys",
                "effective_system_prompt": "sys",
                "is_agentic": True,
                "extra_context": "",
                "prefetched_json": "",
                "prefetch_satisfied_tools": set(),
                "bundled_raw_data": {
                    "treasury_yields": {"yields_by_tenor": {"10Y": [{"yield_pct": 5.07}]}},
                    "vix": {"latest": {"close": 20.26}},
                },
            }
        ),
    )
    monkeypatch.setattr(
        BriefContaminationGuard,
        "get_sticky_currencies",
        AsyncMock(return_value={"USD": "bullish", "XAU": "bullish"}),
    )
    monkeypatch.setattr(
        stage,
        "_finalize_stage1_brief",
        AsyncMock(return_value={"success": True, "brief_id": 464}),
    )

    res = await stage.run(db_session)
    assert res == {"success": True, "brief_id": 464}
    assert captured["max_tool_turns"] == 5
    user_msg = str(captured["user_message"])
    assert "[PRE-FETCHED DATA]" not in user_msg
    assert "[VERIFIED EMPIRICAL ANCHORS" in user_msg
    assert "treasury_10y_yield_pct=5.07" in user_msg
    assert "5. Supply `priced_in_assessment`" in user_msg
    assert "XAU=bullish" in user_msg
