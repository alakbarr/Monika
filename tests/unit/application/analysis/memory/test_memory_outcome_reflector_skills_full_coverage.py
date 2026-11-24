"""Comprehensive coverage tests for OutcomeLinker, TradeReflector, SessionSearchEngine, and Skill evolution/curation."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import monika.application.analysis.memory.reflector as reflector_mod
import monika.application.analysis.memory.skill_evolution as skill_evo_mod
import monika.core.primitives.clock as clock
from monika.application.analysis.memory.outcome_linker import OutcomeLinker
from monika.application.analysis.memory.playbook_ledger import PlaybookLedger
from monika.application.analysis.memory.playbook_lifecycle import PlaybookLifecycleManager
from monika.application.analysis.memory.reflector import TradeReflector
from monika.application.analysis.memory.session_search import SessionSearchEngine
from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer
from monika.application.analysis.memory.skill_curator import SkillCurator
from monika.application.analysis.memory.skill_evolution import MicroPlaybookCompiler
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.domain.ports.analysis_repository import register_analysis_data_port_factory
from monika.domain.ports.macro_data_port import register_macro_data_port_factory
from monika.domain.ports.memory_store_port import register_memory_store_port_factory
from monika.domain.ports.runtime_ports import (
    register_db_session_scope_factory,
    register_embedding_fn,
    register_execution_runtime_ports,
    register_llm_client_factory,
    register_safe_commit_fn,
)


def _restore_ports() -> None:
    ensure_infra_ports_registered({})


@pytest.mark.asyncio
async def test_outcome_linker_all_closed_and_whatif_branches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_session
) -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(now)
    try:
        # 1. Init fallback branches when optional imports fail (27-30, 38-40)
        with monkeypatch.context() as mp:
            setitem_fn = getattr(mp, "setitem")
            setitem_fn(sys.modules, "monika.application.analysis.memory.skill_crystallizer", None)
            setitem_fn(sys.modules, "monika.application.analysis.memory.background_review", None)
            ol_fallback = OutcomeLinker({})
            assert ol_fallback.crystallizer is None and ol_fallback.bg_review is None

        ol = OutcomeLinker({})
        ol.lifecycle_manager = PlaybookLifecycleManager(str(tmp_path / "ol_pb"))
        ol.crystallizer = SkillCrystallizer({})
        ol.crystallizer.SKILLS_DIR = tmp_path / "ol_cryst"
        ol.crystallizer.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        setattr(ol, "reflector", SimpleNamespace(reflect_on_trade=AsyncMock()))
        setattr(ol, "bg_review", SimpleNamespace(schedule_review=AsyncMock()))

        rollback_mock = AsyncMock()
        fake_sess = SimpleNamespace(rollback=rollback_mock)

        # process_closed_position empty analysis_id & None port
        await ol.process_closed_position(fake_sess, 0, 10.0, 1.0, "tp")
        register_memory_store_port_factory(lambda _s: None)
        await ol.process_closed_position(fake_sess, 1, 10.0, 1.0, "tp")

        class _ClosedMemPort:
            def __init__(self, fail_update: bool = False) -> None:
                self.fail_update = fail_update
                self.updates: list[dict[str, Any]] = []

            async def get_pending_reflection_by_analysis(self, aid: int):
                if aid == 999:
                    return None
                return {"id": 10, "symbol": "EURUSD", "decision": "BUY", "outcome_pnl_usd": 0.0}

            async def update_reflection(self, rid: int, data: dict[str, Any], label: str = "") -> None:
                if self.fail_update:
                    raise RuntimeError("update boom")
                self.updates.append(data)

            async def get_pending_whatifs(self, cutoff: Any):
                return []

        class _ClosedAnaPort:
            def __init__(self, verdict: str, with_sl: bool = True) -> None:
                self.verdict = verdict
                self.with_sl = with_sl

            async def get_analysis_by_id(self, aid: int):
                return {
                    "debate_verdict": self.verdict,
                    "debate_reason": "r",
                    "market_regime_at_analysis": "TRENDING",
                    "source_strategy_id": "nonexistent_strat",
                    "entry_price": 1.1000,
                    "stop_loss": 1.0950 if self.with_sl else None,
                    "take_profit": 1.1150,
                }

            async def get_ohlcv_bars(self, *a: Any, **kw: Any):
                return [{"close": 1.1050}]

        register_safe_commit_fn(AsyncMock())
        # Not found reflection -> early exit
        register_memory_store_port_factory(lambda _s: _ClosedMemPort())
        await ol.process_closed_position(fake_sess, 999, 10.0, 1.0, "tp")

        # avoid+win, alpha calc, source_strategy_id decay fail caught, defer_reflection=True
        register_analysis_data_port_factory(lambda _s: _ClosedAnaPort("avoid"))
        await ol.process_closed_position(
            fake_sess,
            1,
            100.0,
            2.0,
            "tp",
            entry_time=now - timedelta(hours=2),
            exit_time=now,
            asset_return_pct=1.0,
            defer_reflection=True,
        )
        # buy+loss + missing SL fallback r_mult=-1.0 + defer_reflection=False + bg_review
        register_analysis_data_port_factory(lambda _s: _ClosedAnaPort("buy", with_sl=False))
        await ol.process_closed_position(fake_sess, 2, -50.0, 1.0, "sl", defer_reflection=False)
        # hold same verdict + partial_tp
        register_analysis_data_port_factory(lambda _s: _ClosedAnaPort("hold", with_sl=False))
        await ol.process_closed_position(fake_sess, 3, 25.0, 0.5, "partial_tp")

        # avoid+loss -> else branch, missing market_regime_at_analysis, None lifecycle/crystallizer/bg_review, decay error
        class _NoRegimeAnaPort:
            def __init__(self, verdict: str | None = "avoid", sid: str | None = "strat_err") -> None:
                self.verdict = verdict
                self.sid = sid

            async def get_analysis_by_id(self, aid: int):
                return {
                    "debate_verdict": self.verdict,
                    "market_regime_at_analysis": None,
                    "source_strategy_id": self.sid,
                }

        import monika.application.analysis.strategies.decay_monitor as dm_mod

        with monkeypatch.context() as mp:
            mp.setattr(
                dm_mod,
                "get_strategy_decay_monitor",
                lambda: SimpleNamespace(
                    record_trade_outcome=lambda **_kw: None,
                    save_to_db=AsyncMock(side_effect=RuntimeError("decay err")),
                ),
            )
            register_analysis_data_port_factory(lambda _s: _NoRegimeAnaPort())
            await ol.process_closed_position(fake_sess, 6, -15.0, 1.0, "sl", defer_reflection=False)
            register_analysis_data_port_factory(lambda _s: _NoRegimeAnaPort(verdict=None, sid=None))
            await ol.process_closed_position(fake_sess, 8, 25.0, 1.0, "tp", defer_reflection=False)

        ol_none = OutcomeLinker({})
        ol_none.lifecycle_manager = None
        ol_none.crystallizer = None
        ol_none.bg_review = None
        setattr(ol_none, "reflector", SimpleNamespace(reflect_on_trade=AsyncMock()))
        register_analysis_data_port_factory(lambda _s: _ClosedAnaPort("hold", with_sl=False))
        await ol_none.process_closed_position(fake_sess, 7, 15.0, 1.0, "tp", defer_reflection=True)

        # Lifecycle exception caught gracefully + outer rollback
        setattr(
            ol,
            "lifecycle_manager",
            SimpleNamespace(record_trade_outcome=MagicMock(side_effect=RuntimeError("life boom"))),
        )
        await ol.process_closed_position(fake_sess, 4, 10.0, 1.0, "tp", defer_reflection=False)
        register_memory_store_port_factory(lambda _s: _ClosedMemPort(fail_update=True))
        await ol.process_closed_position(fake_sess, 5, 10.0, 1.0, "tp")

        register_memory_store_port_factory(lambda _s: None)
        await ol.process_paper_whatifs(fake_sess)

        # process_paper_whatifs covering WAIT brackets, fallback bars, tp_hit/sl_hit/24h_time_limit, inner & outer errs
        class _WhatifPort:
            def __init__(
                self, items: list[dict[str, Any]], bars: list[dict[str, Any]], fail_ref_status: bool = False
            ) -> None:
                self.items = items
                self.bars = bars
                self.fail_ref_status = fail_ref_status
                self.updated: list[dict[str, Any]] = []

            async def get_pending_whatifs(self, cutoff: Any):
                return self.items

            async def get_analysis_by_id(self, aid: int):
                return {}

            async def get_ohlcv_bars_window(self, *a: Any, **kw: Any):
                return self.bars

            async def get_ohlcv_bars(self, *a: Any, **kw: Any):
                return [{"close": 1.1040}]

            async def update_reflection(self, rid: int, data: dict[str, Any], label: str = "") -> None:
                if data.get("status") == "error" and self.fail_ref_status:
                    raise RuntimeError("rb err")
                if data.get("status") == "resolved" and rid == 88:
                    raise RuntimeError("inner err")
                self.updated.append(data)

            async def get_reflection_by_id(self, rid: int):
                return {"id": rid, "status": "pending_whatif"}

        base_ana = {
            "generated_at": now - timedelta(hours=30),
            "price_24h_after": None,
            "stop_loss": None,
            "take_profit": None,
        }
        items = [
            {
                "reflection": {"id": 1, "symbol": "UNKNOWN", "decision": "BUY", "whatif_entry_price": 1.1000},
                "analysis": {**base_ana, "stop_loss": 1.1500, "take_profit": 1.0500},
            },
            {
                "reflection": {"id": 2, "symbol": "UNKNOWN", "decision": "SELL", "whatif_entry_price": 1.1000},
                "analysis": {**base_ana, "stop_loss": 1.0500, "take_profit": 1.1500},
            },
            {
                "reflection": {"id": 3, "symbol": "UNKNOWN", "decision": "WAIT", "whatif_entry_price": 1.1000},
                "analysis": {**base_ana, "take_profit": 1.1100},
            },
            {
                "reflection": {"id": 4, "symbol": "UNKNOWN", "decision": "WAIT", "whatif_entry_price": 1.1000},
                "analysis": {**base_ana, "take_profit": 1.0900},
            },
            {
                "reflection": {"id": 5, "symbol": "UNKNOWN", "decision": "WAIT", "whatif_entry_price": 1.1000},
                "analysis": {**base_ana, "stop_loss": 1.0900},
            },
            {
                "reflection": {"id": 6, "symbol": "UNKNOWN", "decision": "WAIT", "whatif_entry_price": 1.1000},
                "analysis": {**base_ana, "stop_loss": 1.1100},
            },
            {
                "reflection": {"id": 7, "symbol": "UNKNOWN", "decision": "HOLD", "whatif_entry_price": 1.1000},
                "analysis": base_ana,
            },
        ]
        # Scenario A: 24h time limit (bars don't hit SL/TP)
        register_macro_data_port_factory(lambda _s: None)
        p_24h = _WhatifPort(items, [{"high": 1.1005, "low": 1.0995, "close": 1.1002}])
        register_memory_store_port_factory(lambda _s: p_24h)
        register_analysis_data_port_factory(lambda _s: p_24h)
        await ol.process_paper_whatifs(fake_sess)
        assert any(u.get("exit_reason") == "24h_time_limit" for u in p_24h.updated)

        # Scenario B: empty bars from window -> fallback get_ohlcv_bars (and also empty fallback)
        p_empty_bars = _WhatifPort([items[0]], [])
        register_memory_store_port_factory(lambda _s: p_empty_bars)
        register_analysis_data_port_factory(lambda _s: p_empty_bars)
        await ol.process_paper_whatifs(fake_sess)

        class _NoFallbackBarsPort(_WhatifPort):
            async def get_ohlcv_bars(self, *a: Any, **kw: Any):
                return []

        p_no_fb = _NoFallbackBarsPort([items[0]], [])
        register_memory_store_port_factory(lambda _s: p_no_fb)
        register_analysis_data_port_factory(lambda _s: p_no_fb)
        await ol.process_paper_whatifs(fake_sess)

        # Scenario C: both SL and TP hit, SL-only hit, TP/SL hit with proposed_tp=None / proposed_sl=None
        p_sl_only = _WhatifPort(
            [
                {
                    "reflection": {"id": 10, "symbol": "UNKNOWN", "decision": "BUY", "whatif_entry_price": 1.1000},
                    "analysis": base_ana,
                }
            ],
            [{"high": 1.1010, "low": 1.0900, "close": 1.0920}],
        )
        register_memory_store_port_factory(lambda _s: p_sl_only)
        register_analysis_data_port_factory(lambda _s: p_sl_only)
        await ol.process_paper_whatifs(fake_sess)
        assert p_sl_only.updated[-1]["exit_reason"] == "sl_hit"

        p_tp_fallback = _WhatifPort(
            [
                {
                    "reflection": {"id": 14, "symbol": "UNKNOWN", "decision": "BUY", "whatif_entry_price": 1.1000},
                    "analysis": base_ana,
                }
            ],
            [{"high": 1.1200, "low": 1.0990, "close": 1.1150}],
        )
        register_memory_store_port_factory(lambda _s: p_tp_fallback)
        register_analysis_data_port_factory(lambda _s: p_tp_fallback)
        await ol.process_paper_whatifs(fake_sess)
        assert p_tp_fallback.updated[-1]["exit_reason"] == "tp_hit"

        p_sl = _WhatifPort(
            [
                {
                    "reflection": {"id": 11, "symbol": "UNKNOWN", "decision": "BUY", "whatif_entry_price": 1.1000},
                    "analysis": {**base_ana, "stop_loss": 1.0950, "take_profit": 1.1100},
                }
            ],
            [{"high": 1.1200, "low": 1.0900, "close": 1.1000}],
        )
        register_memory_store_port_factory(lambda _s: p_sl)
        register_analysis_data_port_factory(lambda _s: p_sl)
        await ol.process_paper_whatifs(fake_sess)
        assert p_sl.updated[-1]["exit_reason"] == "sl_hit"

        p_tp = _WhatifPort(
            [
                {
                    "reflection": {"id": 12, "symbol": "UNKNOWN", "decision": "SELL", "whatif_entry_price": 1.1000},
                    "analysis": {**base_ana, "stop_loss": 1.1100, "take_profit": 1.0900},
                }
            ],
            [{"high": 1.1020, "low": 1.0890, "close": 1.0900}],
        )
        register_memory_store_port_factory(lambda _s: p_tp)
        register_analysis_data_port_factory(lambda _s: p_tp)
        await ol.process_paper_whatifs(fake_sess)
        assert p_tp.updated[-1]["exit_reason"] == "tp_hit"

        # Scenario D: path-dependent error + inner non-pending_whatif & pending_whatif error update + rollback fail recovery
        class _ErrBarsWhatifPort(_WhatifPort):
            async def get_ohlcv_bars_window(self, *a: Any, **kw: Any):
                raise RuntimeError("bars err")

        ana_err_bars = _ErrBarsWhatifPort(
            [
                {
                    "reflection": {"id": 13, "symbol": "UNKNOWN", "decision": "BUY", "whatif_entry_price": 1.1000},
                    "analysis": {**base_ana, "price_24h_after": 1.1020},
                }
            ],
            [],
        )
        register_memory_store_port_factory(lambda _s: ana_err_bars)
        register_analysis_data_port_factory(lambda _s: ana_err_bars)
        await ol.process_paper_whatifs(fake_sess)

        class _ResolvedCheckPort(_WhatifPort):
            async def get_reflection_by_id(self, rid: int):
                return {"id": rid, "status": "resolved" if rid == 89 else "pending_whatif"}

            async def update_reflection(self, rid: int, data: dict[str, Any], label: str = "") -> None:
                if data.get("status") == "resolved" and rid in (88, 89):
                    raise RuntimeError("inner err")
                self.updated.append(data)

        p_inner_ok = _ResolvedCheckPort(
            [
                {
                    "reflection": {"id": 88, "symbol": "UNKNOWN", "decision": "BUY", "whatif_entry_price": 1.1000},
                    "analysis": base_ana,
                },
                {
                    "reflection": {"id": 89, "symbol": "UNKNOWN", "decision": "BUY", "whatif_entry_price": 1.1000},
                    "analysis": base_ana,
                },
            ],
            [{"high": 1.1005, "low": 1.0995, "close": 1.1002}],
        )
        register_memory_store_port_factory(lambda _s: p_inner_ok)
        register_analysis_data_port_factory(lambda _s: p_inner_ok)
        await ol.process_paper_whatifs(fake_sess)
        assert any(u.get("status") == "error" for u in p_inner_ok.updated)

        p_inner = _WhatifPort(
            [
                {
                    "reflection": {"id": 88, "symbol": "UNKNOWN", "decision": "BUY", "whatif_entry_price": 1.1000},
                    "analysis": base_ana,
                }
            ],
            [{"high": 1.1005, "low": 1.0995, "close": 1.1002}],
            fail_ref_status=True,
        )
        register_memory_store_port_factory(lambda _s: p_inner)
        register_analysis_data_port_factory(lambda _s: p_inner)
        await ol.process_paper_whatifs(fake_sess)

        def _outer_err(_s: Any) -> Any:
            raise RuntimeError("outer whatif err")

        register_memory_store_port_factory(_outer_err)
        await ol.process_paper_whatifs(fake_sess)
    finally:
        clock.reset_to_system_time()
        _restore_ports()


@pytest.mark.asyncio
async def test_trade_reflector_all_critique_fallback_and_branches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_session
) -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(now)
    try:
        # 1. TradeReflector(None) fallback when settings.yaml missing/corrupt (127-128)
        monkeypatch.setattr(reflector_mod, "resolve_config_path", lambda _n: tmp_path / "missing_settings.yaml")
        tr_cfg = TradeReflector(settings=None)
        assert isinstance(tr_cfg.settings, dict)

        # 2. _verify_reflection_quality & _parse_reflection_payload edge cases
        tr = TradeReflector(settings={})
        assert tr._verify_reflection_quality("not-dict", True)[0] is False
        assert tr._verify_reflection_quality({"specific_lesson": "short"}, True)[0] is False
        assert (
            tr._verify_reflection_quality({"specific_lesson": "Always be more careful when trading."}, True)[0] is False
        )
        assert (
            tr._verify_reflection_quality(
                {"specific_lesson": "Concrete structural observation.", "lesson_tags": []}, True
            )[0]
            is False
        )
        assert (
            tr._verify_reflection_quality(
                {"specific_lesson": "Concrete structural observation.", "lesson_tags": ["bad_tag"]}, True
            )[0]
            is False
        )
        assert (
            tr._verify_reflection_quality(
                {
                    "specific_lesson": "Concrete structural observation.",
                    "lesson_tags": ["sl_too_tight"],
                    "outcome_process_classification": "bad_process_bad_outcome",
                },
                True,
            )[0]
            is False
        )
        assert (
            tr._verify_reflection_quality(
                {
                    "specific_lesson": "Concrete structural observation.",
                    "lesson_tags": ["well_executed_setup"],
                    "outcome_process_classification": "good_process_good_outcome",
                },
                False,
            )[0]
            is False
        )
        assert tr._parse_reflection_payload("") is None
        assert tr._parse_reflection_payload("not valid json") is None

        # 3. _generate_deterministic_fallback whatif profit & loss
        wf_win = tr._generate_deterministic_fallback(
            SimpleNamespace(
                was_profitable=True,
                is_paper_whatif=True,
                alpha_return=1.2,
                benchmark_name="DXY",
                whatif_hypothetical_pnl_pips=25,
            ),
            {},
        )
        assert wf_win["outcome_process_classification"] == "good_process_good_outcome"
        wf_loss = tr._generate_deterministic_fallback(
            SimpleNamespace(
                was_profitable=False,
                is_paper_whatif=True,
                alpha_return=-1.0,
                benchmark_name="DXY",
                whatif_hypothetical_pnl_pips=-15,
            ),
            {},
        )
        assert wf_loss["outcome_process_classification"] == "good_process_bad_outcome"

        # 4. record_pending_reflection None / error & deferred_evaluate_outcome not found / ok
        register_memory_store_port_factory(lambda _s: None)
        assert await tr.record_pending_reflection(db_session, 1, "EURUSD", "BUY", 0.8, 8, "r") is None
        await tr.deferred_evaluate_outcome(db_session, 1, 1.1, "tp", 10.0, 1.0, True)

        def _err_mem(_s: Any) -> Any:
            raise RuntimeError("mem err")

        register_memory_store_port_factory(_err_mem)
        assert await tr.record_pending_reflection(db_session, 1, "EURUSD", "BUY", 0.8, 8, "r") is None

        # 5. reflect_on_trade: enrichment errors, classify_json, self-correction fail->fallback, negative constraint + sound skip, clock fail
        class _RichRefMemPort:
            def __init__(self, row: dict[str, Any]) -> None:
                self.row = row
                self.updates: list[dict[str, Any]] = []

            async def get_reflection_by_id(self, rid: int):
                return self.row if rid != 404 else None

            async def update_reflection(self, rid: int, data: dict[str, Any], label: str = "") -> None:
                self.updates.append(data)

            async def index_reflection_fts(self, rid: int) -> bool:
                raise RuntimeError("fts fail")

            async def get_resolved_reflections_with_regime(self, **kw: Any) -> list[dict[str, Any]]:
                return []

        class _RichRefAnaPort:
            def __init__(self, bad_json: bool = False) -> None:
                self.bad_json = bad_json

            async def get_analysis_by_id(self, aid: int):
                if self.bad_json:
                    return {
                        "confluence_factors_json": "{bad",
                        "specialist_biases_json": "{bad",
                    }
                return {
                    "confluence_score": 9,
                    "confluence_factors_json": '["FVG"]',
                    "specialist_biases_json": '{"smc":"BULLISH"}',
                    "debate_bull_thesis": "bull",
                    "debate_bear_dissent": "bear",
                    "risk_multiplier": 0.75,
                }

            async def get_system_config(self, key: str):
                if self.bad_json:
                    raise RuntimeError("cfg fail")
                if key.startswith("autopsy_"):
                    return '{"patterns":["late"]}'
                return '{"hard_block":false,"recommend_block":false,"quality":"ok"}'

        class _RichRefMacro:
            def __init__(self, fail: bool = False) -> None:
                self.fail = fail

            async def get_latest_vix(self):
                if self.fail:
                    raise RuntimeError("vix fail")
                return {"close": 18.5}

        event_calls: list[str] = []

        class _EventStore:
            async def emit(self, **kw: Any) -> None:
                if kw.get("event_type") == "learning.negative_constraint":
                    raise RuntimeError("neg emit err")
                event_calls.append(str(kw.get("event_type")))

        register_execution_runtime_ports(
            event_store_factory=lambda: _EventStore(),
            order_request_factory=lambda **kw: kw,
            simulated_broker_factory=lambda **kw: None,
        )
        register_embedding_fn(AsyncMock(return_value=[0.1, 0.2]))

        # Self-correction triggers retry exception then falls back keeping parsed reflection_text, emits win branch
        retry_client = SimpleNamespace(
            classify_json=AsyncMock(
                side_effect=[
                    {"reflection_text": "Kept text", "specific_lesson": "too short", "lesson_tags": []},
                    RuntimeError("retry err"),
                ]
            )
        )
        tr_retry = TradeReflector({}, llm_client=retry_client)
        p_win = _RichRefMemPort(
            {
                "id": 1,
                "analysis_id": 10,
                "position_id": 20,
                "symbol": "EURUSD",
                "decision": "BUY",
                "confidence": 0.8,
                "rationale_summary": "r",
                "was_profitable": True,
                "outcome_pnl_usd": 50.0,
                "exit_reason": "tp",
                "holding_hours": 3.0,
                "benchmark_name": "DXY",
                "alpha_return": 1.0,
                "is_paper_whatif": False,
            }
        )
        register_memory_store_port_factory(lambda _s: p_win)
        register_analysis_data_port_factory(lambda _s: _RichRefAnaPort(bad_json=False))
        register_macro_data_port_factory(lambda _s: _RichRefMacro(fail=False))
        await tr_retry.reflect_on_trade(db_session, 404)
        await tr_retry.reflect_on_trade(db_session, 1)
        assert p_win.updates[-1]["reflection_text"] == "Kept text" and "learning.reflection" in event_calls

        # Direct loss deterministic fallback + record_pending_reflection + deferred_evaluate_outcome + generate_content fail->fallback
        fb_non_wf_loss = tr_retry._generate_deterministic_fallback(
            SimpleNamespace(was_profitable=False, is_paper_whatif=False), {}
        )
        assert fb_non_wf_loss["outcome_process_classification"] == "bad_process_bad_outcome"

        class _PersistRefMemPort(_RichRefMemPort):
            async def create_decision_reflection(self, p: dict[str, Any]) -> int:
                return 77

        p_pers = _PersistRefMemPort(p_win.row)
        register_memory_store_port_factory(lambda _s: p_pers)
        assert await tr_retry.record_pending_reflection(db_session, 1, "EURUSD", "BUY", 0.8, 8, "ok") == 77

        gen_c_client = SimpleNamespace(generate_content=AsyncMock(return_value="unparseable string response"))
        tr_gc = TradeReflector({}, llm_client=gen_c_client)

        class _PartialAnaPort:
            def __init__(self, sb: str = "{bad") -> None:
                self.sb = sb

            async def get_analysis_by_id(self, aid: int):
                return {"confluence_factors_json": None, "specialist_biases_json": self.sb}

            async def get_system_config(self, key: str):
                return None

        register_analysis_data_port_factory(lambda _s: _PartialAnaPort(""))
        register_execution_runtime_ports(
            event_store_factory=lambda: None,
            order_request_factory=lambda **kw: kw,
            simulated_broker_factory=lambda **kw: None,
        )
        with monkeypatch.context() as mp:
            import monika.application.analysis.memory.skill_crystallizer as sc_ref_mod

            mp.setattr(
                sc_ref_mod.SkillCrystallizer,
                "evaluate_and_crystallize",
                AsyncMock(side_effect=RuntimeError("cry err")),
            )
            await tr_gc.deferred_evaluate_outcome(db_session, 1, 1.1, "tp", 20.0, 1.0, True)

        register_analysis_data_port_factory(lambda _s: _PartialAnaPort("{bad"))
        register_embedding_fn(AsyncMock(return_value=None))
        await tr_gc.reflect_on_trade(db_session, 1)
        register_embedding_fn(AsyncMock(return_value=[0.1, 0.2]))

        register_memory_store_port_factory(lambda _s: None)
        await tr_gc.reflect_on_trade(db_session, 1)

        # Bad JSON specialist fallback handled + negative constraint when TradingEventStore is None
        p_bad_tags = _RichRefMemPort(
            {
                "id": 5,
                "analysis_id": 14,
                "symbol": "GBPUSD",
                "decision": "SELL",
                "confidence": 0.7,
                "rationale_summary": "r",
                "was_profitable": False,
                "outcome_pnl_usd": -50.0,
                "is_paper_whatif": False,
                "exit_reason": "sl",
                "holding_hours": 1.0,
                "benchmark_name": None,
                "alpha_return": None,
            }
        )
        with monkeypatch.context() as mp:
            import monika.application.analysis.memory.reflector as ref_m

            mp.setattr(ref_m.json, "loads", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("json err")))
            register_memory_store_port_factory(lambda _s: p_bad_tags)
            await TradeReflector(
                {},
                llm_client=SimpleNamespace(
                    classify_json=AsyncMock(
                        return_value={
                            "reflection_text": "Valid text",
                            "specific_lesson": "Wait for liquidity sweep before selling.",
                            "next_trade_adjustment": "Use limit.",
                            "alpha_lesson": "alpha",
                            "lesson_tags": ["sl_too_tight"],
                            "process_was_sound": False,
                            "outcome_process_classification": "bad_process_bad_outcome",
                        }
                    )
                ),
            ).reflect_on_trade(db_session, 5)

        register_memory_store_port_factory(lambda _s: p_bad_tags)
        await TradeReflector(
            {},
            llm_client=SimpleNamespace(
                classify_json=AsyncMock(
                    return_value={
                        "reflection_text": "Valid text",
                        "specific_lesson": "Wait for liquidity sweep before selling.",
                        "next_trade_adjustment": "Use limit.",
                        "alpha_lesson": "alpha",
                        "lesson_tags": ["sl_too_tight"],
                        "process_was_sound": False,
                        "outcome_process_classification": "bad_process_bad_outcome",
                    }
                )
            ),
        ).reflect_on_trade(db_session, 5)

        register_execution_runtime_ports(
            event_store_factory=lambda: _EventStore(),
            order_request_factory=lambda **kw: kw,
            simulated_broker_factory=lambda **kw: None,
        )
        register_embedding_fn(AsyncMock(return_value=[0.1, 0.2]))

        # Loss sound-process skip branch (lines 634-639) + enrichment errors + whatif labels + negative constraint + event fail
        good_json_sound_loss = {
            "reflection_text": "Valid reflection explanation text here",
            "specific_lesson": "Wait for M15 confirmation before entry.",
            "next_trade_adjustment": "Use limit order.",
            "alpha_lesson": "Alpha",
            "lesson_tags": ["well_executed_setup"],
            "process_was_sound": True,
            "outcome_process_classification": "good_process_bad_outcome",
            "macro_thesis_correct": True,
            "synthesis_adjudication_sound": True,
        }
        client_sound = SimpleNamespace(classify_json=AsyncMock(return_value=good_json_sound_loss))
        tr_sound = TradeReflector({}, llm_client=client_sound)
        p_loss = _RichRefMemPort(
            {
                "id": 2,
                "analysis_id": 11,
                "position_id": 21,
                "symbol": "EURUSD",
                "decision": "BUY",
                "confidence": 0.8,
                "rationale_summary": "r",
                "was_profitable": False,
                "outcome_pnl_usd": -20.0,
                "whatif_hypothetical_pnl_pips": -10.0,
                "is_paper_whatif": True,
                "benchmark_name": None,
                "alpha_return": None,
            }
        )
        register_memory_store_port_factory(lambda _s: p_loss)
        register_analysis_data_port_factory(lambda _s: _RichRefAnaPort(bad_json=True))
        register_macro_data_port_factory(lambda _s: _RichRefMacro(fail=True))
        await tr_sound.reflect_on_trade(db_session, 2)

        # Negative constraint actual creation + learning.reflection emit failure + embedding failure
        bad_proc_loss = {
            **good_json_sound_loss,
            "lesson_tags": ["sl_too_tight"],
            "process_was_sound": False,
            "outcome_process_classification": "bad_process_bad_outcome",
        }
        client_neg = SimpleNamespace(classify_json=AsyncMock(return_value=bad_proc_loss))
        tr_neg = TradeReflector({}, llm_client=client_neg)
        register_embedding_fn(AsyncMock(side_effect=RuntimeError("embed fail")))

        class _ErrReflectEvent:
            async def emit(self, **kw: Any) -> None:
                raise RuntimeError("emit err")

        register_execution_runtime_ports(
            event_store_factory=lambda: _ErrReflectEvent(),
            order_request_factory=lambda **kw: kw,
            simulated_broker_factory=lambda **kw: None,
        )
        p_neg = _RichRefMemPort(
            {
                "id": 3,
                "analysis_id": 12,
                "symbol": "GBPUSD",
                "decision": "SELL",
                "confidence": 0.7,
                "rationale_summary": "r",
                "was_profitable": False,
                "outcome_pnl_usd": -50.0,
                "is_paper_whatif": False,
                "exit_reason": "sl",
                "holding_hours": 1.0,
                "benchmark_name": None,
                "alpha_return": None,
            }
        )
        register_memory_store_port_factory(lambda _s: p_neg)
        await tr_neg.reflect_on_trade(db_session, 3)

        # clock.now raises inside try block (560-561, 604->exit)
        p_clk = _RichRefMemPort(
            {
                "id": 4,
                "analysis_id": 13,
                "symbol": "GBPUSD",
                "decision": "SELL",
                "confidence": 0.7,
                "rationale_summary": "r",
                "was_profitable": True,
                "outcome_pnl_usd": 10.0,
                "is_paper_whatif": False,
                "exit_reason": "tp",
                "holding_hours": 1.0,
                "benchmark_name": None,
                "alpha_return": None,
                "status": "pending",
            }
        )
        register_memory_store_port_factory(lambda _s: p_clk)
        monkeypatch.setattr(clock, "now", lambda: (_ for _ in ()).throw(RuntimeError("clk boom")))
        await tr_neg.reflect_on_trade(db_session, 4)
        monkeypatch.undo()
    finally:
        clock.reset_to_system_time()
        _restore_ports()


@pytest.mark.asyncio
async def test_session_search_and_skill_crystallizer_curator_evolution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_session
) -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    clock.set_simulated_now(now)
    try:
        # --- SessionSearchEngine ---
        sse = SessionSearchEngine()
        assert sse.compute_cosine_similarity([], [1.0]) == 0.0
        assert sse.compute_cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
        assert await sse.get_symbol_precedents("") == []
        assert await sse.search("") == []
        assert await sse.get_symbol_precedents_hybrid("") == []

        class _SSMemPort:
            def __init__(self, fail_mode: str = "") -> None:
                self.fail_mode = fail_mode

            def is_postgres_session(self) -> bool:
                return True

            async def detect_pgvector(self) -> bool:
                return self.fail_mode == "pgv"

            async def query_symbol_precedents(self, sym: str, limit: int, **kw: Any):
                if self.fail_mode == "prec_err":
                    raise RuntimeError("prec err")
                return [
                    {
                        "id": 1,
                        "symbol": sym,
                        "decision": "BUY",
                        "confidence": 0.8,
                        "confluence_score": 8,
                        "rationale_summary": "r",
                        "outcome_pnl_usd": None,
                        "is_paper_whatif": True,
                        "whatif_hypothetical_pnl_pips": 15.0,
                        "exit_reason": "tp",
                        "alpha_lesson": "good",
                        "reflection_text": None,
                        "created_at": now,
                    },
                    {
                        "id": 3,
                        "symbol": sym,
                        "decision": "SELL",
                        "confidence": 0.9,
                        "confluence_score": 9,
                        "rationale_summary": "exec",
                        "outcome_pnl_usd": 45.0,
                        "is_paper_whatif": False,
                        "whatif_hypothetical_pnl_pips": None,
                        "exit_reason": None,
                        "alpha_lesson": None,
                        "reflection_text": None,
                        "created_at": now,
                    },
                    {
                        "id": 4,
                        "symbol": sym,
                        "decision": "HOLD",
                        "confidence": 0.5,
                        "confluence_score": 5,
                        "rationale_summary": "wf_no_pips",
                        "outcome_pnl_usd": None,
                        "is_paper_whatif": True,
                        "whatif_hypothetical_pnl_pips": None,
                        "exit_reason": None,
                        "alpha_lesson": None,
                        "reflection_text": None,
                        "created_at": now,
                    },
                ]

            async def query_search_sparse_and_dense(self, query: str, limit: int, **kw: Any):
                if self.fail_mode == "search_err":
                    raise RuntimeError("search err")
                dense_items = (
                    [
                        {
                            "id": 2,
                            "symbol": "EURUSD",
                            "decision": "SELL",
                            "confidence": 0.7,
                            "confluence_score": 7,
                            "rationale_summary": "s",
                            "outcome_pnl_usd": None,
                            "is_paper_whatif": True,
                            "whatif_hypothetical_pnl_pips": 10.0,
                            "exit_reason": None,
                            "alpha_lesson": None,
                            "reflection_text": None,
                            "specific_lesson": None,
                            "next_trade_adjustment": None,
                            "lesson_tags": None,
                            "created_at": None,
                            "embedding": None,
                        }
                    ]
                    if self.fail_mode == "no_emb"
                    else [
                        {
                            "id": 2,
                            "symbol": "EURUSD",
                            "decision": "SELL",
                            "confidence": 0.7,
                            "confluence_score": 7,
                            "rationale_summary": "s",
                            "outcome_pnl_usd": None,
                            "is_paper_whatif": True,
                            "whatif_hypothetical_pnl_pips": 10.0,
                            "exit_reason": None,
                            "alpha_lesson": None,
                            "reflection_text": None,
                            "specific_lesson": None,
                            "next_trade_adjustment": None,
                            "lesson_tags": None,
                            "created_at": None,
                            "embedding": [1.0, 0.0],
                        }
                    ]
                )
                return {
                    "sparse": [
                        {
                            "id": 2,
                            "symbol": "EURUSD",
                            "decision": "SELL",
                            "confidence": 0.7,
                            "confluence_score": 7,
                            "rationale_summary": "s",
                            "outcome_pnl_usd": None,
                            "is_paper_whatif": True,
                            "whatif_hypothetical_pnl_pips": 10.0,
                            "exit_reason": "tp",
                            "alpha_lesson": "alpha",
                            "reflection_text": None,
                            "specific_lesson": "spec",
                            "next_trade_adjustment": "adj",
                            "lesson_tags": "[]",
                            "created_at": None,
                            "embedding": None,
                        }
                    ],
                    "dense": dense_items,
                }

            async def query_symbol_precedents_candidates(self, sym: str, **kw: Any):
                if self.fail_mode == "hyb_err":
                    raise RuntimeError("hyb err")
                if self.fail_mode == "hyb_empty":
                    return {"candidates": [], "pgv_dense": []}
                return {
                    "candidates": [
                        {
                            "id": 10,
                            "symbol": sym,
                            "decision": "BUY",
                            "confidence": 0.8,
                            "confluence_score": 8,
                            "rationale_summary": "trending breakout setup",
                            "outcome_pnl_usd": 40.0,
                            "was_profitable": True,
                            "process_was_sound": True,
                            "is_paper_whatif": False,
                            "whatif_hypothetical_pnl_pips": None,
                            "exit_reason": "tp",
                            "alpha_lesson": "breakout confirmed",
                            "reflection_text": "trending market",
                            "specific_lesson": "l",
                            "next_trade_adjustment": "n",
                            "lesson_tags": "[]",
                            "created_at": now - timedelta(days=5),
                            "embedding": [1.0, 0.0],
                        },
                        {
                            "id": 11,
                            "symbol": sym,
                            "decision": "SELL",
                            "confidence": 0.6,
                            "confluence_score": 6,
                            "rationale_summary": "other",
                            "outcome_pnl_usd": -10.0,
                            "was_profitable": False,
                            "process_was_sound": False,
                            "is_paper_whatif": False,
                            "whatif_hypothetical_pnl_pips": None,
                            "exit_reason": "sl",
                            "alpha_lesson": None,
                            "reflection_text": "range",
                            "specific_lesson": None,
                            "next_trade_adjustment": None,
                            "lesson_tags": None,
                            "created_at": now.replace(tzinfo=None),
                            "embedding": None,
                        },
                    ],
                    "pgv_dense": [
                        {
                            "id": 99,
                            "symbol": sym,
                            "decision": "BUY",
                            "confidence": 0.9,
                            "confluence_score": 9,
                            "rationale_summary": "pgv match",
                            "outcome_pnl_usd": None,
                            "was_profitable": None,
                            "process_was_sound": True,
                            "is_paper_whatif": False,
                            "whatif_hypothetical_pnl_pips": None,
                            "exit_reason": None,
                            "alpha_lesson": None,
                            "reflection_text": None,
                            "specific_lesson": None,
                            "next_trade_adjustment": None,
                            "lesson_tags": None,
                            "created_at": None,
                            "embedding": None,
                        }
                    ]
                    if self.fail_mode == "pgv"
                    else [],
                }

            async def index_reflection_fts(self, rid: int, custom_text: Any = None) -> bool:
                return True

            async def update_reflection_outcome_db(self, rid: int, data: dict[str, Any]) -> bool:
                return True

        @asynccontextmanager
        async def _sse_scope():
            yield db_session

        register_db_session_scope_factory(_sse_scope)
        register_embedding_fn(AsyncMock(side_effect=RuntimeError("no emb")))

        register_memory_store_port_factory(lambda _s: _SSMemPort(""))
        assert sse._is_postgres_session(db_session) is True
        assert await sse.get_symbol_precedents("EURUSD")
        assert await sse.search("EURUSD", query_vector=None)
        assert await sse.search("EURUSD", query_vector=[1.0, 0.0])
        sse._has_pgvector = None
        assert await sse.hybrid_search("breakout", symbol="EURUSD", session=db_session, query_vector=[1.0, 0.0])
        assert sse.index_session(1) is True and sse.update_session_outcome(1) is True
        assert await sse.index_session(db_session, 1) is True
        assert await sse.update_session_outcome(db_session, 1, {}) is True
        assert await sse.get_symbol_precedents_hybrid("EURUSD", current_regime="trend | extra", setup_text="breakout")
        assert await sse.get_symbol_precedents_hybrid("EURUSD", session=db_session, query_vector=[1.0, 0.0])
        assert (
            sse.compute_precedent_hybrid_score(
                SimpleNamespace(
                    symbol="",
                    decision="",
                    rationale_summary="",
                    alpha_lesson="",
                    reflection_text="",
                    was_profitable=None,
                    outcome_pnl_usd=None,
                    process_was_sound=False,
                    created_at=None,
                ),
                current_regime="unmatched",
                setup_tokens={"x"},
            )["keyword_score"]
            == 0.1
        )
        assert (
            sse.compute_precedent_hybrid_score(
                SimpleNamespace(
                    symbol="EURUSD",
                    decision="BUY",
                    rationale_summary="abc",
                    alpha_lesson="",
                    reflection_text="",
                    was_profitable=None,
                    outcome_pnl_usd=None,
                    process_was_sound=False,
                    created_at=None,
                ),
                current_regime="unmatched",
                setup_tokens={"xyz"},
            )["keyword_score"]
            == 0.0
        )

        sse._has_pgvector = None
        register_memory_store_port_factory(lambda _s: _SSMemPort("pgv"))
        assert await sse.search("EURUSD", session=db_session, query_vector=[1.0, 0.0])  # hits _detect_pgvector DB + 190
        assert await sse.search("EURUSD", session=db_session, query_vector=[1.0, 0.0])  # hits cached _has_pgvector (37)
        assert await sse.get_symbol_precedents_hybrid(
            "EURUSD", session=db_session, query_vector=[1.0, 0.0], as_of=now.replace(tzinfo=None)
        )
        sse._has_pgvector = None
        register_memory_store_port_factory(lambda _s: _SSMemPort("no_emb"))
        assert await sse.search("EURUSD", session=db_session, query_vector=[1.0, 0.0])  # 199->198 & 209
        assert await sse.hybrid_search("breakout", symbol=None, session=db_session)  # 284->286

        for fm in ("prec_err", "search_err", "hyb_err", "hyb_empty"):
            register_memory_store_port_factory(lambda _s, m=fm: _SSMemPort(m))
            await sse.get_symbol_precedents("EURUSD", session=db_session)
            await sse.search("EURUSD", session=db_session)
            await sse.get_symbol_precedents_hybrid("EURUSD", session=db_session)

        def _err_scope():
            raise RuntimeError("scope fail")

        register_db_session_scope_factory(_err_scope)
        assert await sse.get_symbol_precedents("EURUSD") == []
        assert await sse.search("EURUSD") == []
        assert await sse.get_symbol_precedents_hybrid("EURUSD") == []

        # --- SkillCrystallizer ---
        monkeypatch.setattr(SkillCrystallizer, "SKILLS_DIR", tmp_path / "cryst_skills")
        from monika.application.analysis.memory.skill_crystallizer import (
            ReadBeforeWriteGuard,
            _extract_deterministic_rules,
            _extract_llm_text,
            _extract_raw_lessons,
            _normalize_playbook_regime,
        )

        assert _normalize_playbook_regime("MEAN_REVERSION_CUSTOM") == "MEAN_REVERTING"
        assert _extract_raw_lessons(
            [
                SimpleNamespace(alpha_lesson="  "),
                SimpleNamespace(alpha_lesson="Dup."),
                SimpleNamespace(alpha_lesson="Dup."),
            ]
        ) == ["Dup."]
        assert _extract_deterministic_rules([])
        assert _extract_deterministic_rules(
            [
                ".",
                "We entered blindly yesterday.",
                "Already ending with dot.",
                "Short sentence. Second clause without dot",
            ]
        )
        assert _extract_llm_text(SimpleNamespace(content="  from content ")) == "from content"
        assert _extract_llm_text(SimpleNamespace(text="  from text  ")) == "from text"
        assert _extract_llm_text(SimpleNamespace()) == ""
        assert ReadBeforeWriteGuard().inspect_and_read(tmp_path / "missing_rbw.md") == ""

        # Bad deprecate names, already deprecated, missing frontmatter, one fence, nonexistent
        sc_dir = tmp_path / "cryst_skills"
        sc_dir.mkdir(parents=True, exist_ok=True)
        (sc_dir / "no_fm.md").write_text("just body lines", encoding="utf-8")
        (sc_dir / "one_fence.md").write_text("---single_fence_only", encoding="utf-8")
        (sc_dir / "already_dep.md").write_text("---\nstatus: deprecated\n---\nbody", encoding="utf-8")
        (sc_dir / "unparseable.md").mkdir()
        sc = SkillCrystallizer(
            {}, llm_client=SimpleNamespace(generate_content=AsyncMock(side_effect=RuntimeError("llm")))
        )
        with monkeypatch.context() as mp:
            mp.setattr(Path, "is_relative_to", lambda _s, _o: False)
            assert sc.deprecate_skill("eurusd_trend") is False
        assert sc.deprecate_skill("../bad") is False
        assert sc.deprecate_skill("does_not_exist") is False
        assert sc.deprecate_skill("already_dep") is True
        assert sc.deprecate_skill("no_fm") is True
        assert sc.deprecate_skill("one_fence") is True
        assert sc.deprecate_skill("unparseable") is False
        assert await sc.record_skill_attribution(skill_name="") == {}
        assert (await sc.record_skill_attribution("test_sk", won=True, pnl=5.0))["status"] == "active"

        class _SCMemAna:
            def __init__(self, mode: str = "norm") -> None:
                self.mode = mode

            async def get_system_config(self, k: str):
                if k == "skill_attribution_sk_y":
                    return json.dumps({"recent_outcomes": [True] * 10})
                return "{bad"

            async def upsert_system_config(self, k: str, v: str) -> None:
                if self.mode == "db_err":
                    raise RuntimeError("upsert err")

            async def get_recent_reflections(self, **kw: Any):
                if kw.get("symbol") == "XAUUSD":
                    return [{"symbol": "XAUUSD", "outcome_pnl_usd": 20.0} for _ in range(6)]
                if kw.get("symbol") == "GBPUSD":
                    return [{"symbol": "GBPUSD", "outcome_pnl_usd": -5.0}]
                return [{"symbol": kw.get("symbol", "EURUSD"), "outcome_pnl_usd": -10.0} for _ in range(6)]

            async def get_resolved_reflections_with_regime(self, **kw: Any):
                if self.mode == "eval_err":
                    raise RuntimeError("eval err")
                if kw.get("symbol") in ("X", "X1", "X2", "X3"):
                    sym_req = kw["symbol"]
                    return [
                        {"symbol": sym_req, "confidence": 0.8, "outcome_pnl_usd": 10.0, "alpha_lesson": "Win trade"}
                        for _ in range(5)
                    ]
                if kw.get("symbol") == "PIPE":
                    return [
                        {
                            "symbol": "PIPE",
                            "reflection_text": "no pipe here",
                            "confidence": 0.8,
                            "outcome_pnl_usd": 10.0,
                            "alpha_lesson": "Win",
                        }
                        for _ in range(5)
                    ]
                if kw.get("symbol") == "EURUSD" and self.mode == "slash":
                    return [
                        {"symbol": "EUR/USD", "confidence": 0.8, "outcome_pnl_usd": 10.0, "alpha_lesson": "Win slash"}
                        for _ in range(5)
                    ]
                if kw.get("symbol") == "FULL":
                    return [
                        {
                            "symbol": "FULL",
                            "market_regime_at_analysis": 123,
                            "reflection_text": "BULLISH | details",
                            "confidence": 0.9,
                            "outcome_pnl_usd": 20.0,
                            "alpha_lesson": "Orderblock mitigation confirmed",
                        }
                        for _ in range(5)
                    ] + [
                        {
                            "symbol": "FULL",
                            "market_regime_at_analysis": "LOW_CLUSTER",
                            "confidence": 0.5,
                            "outcome_pnl_usd": 5.0,
                        }
                    ]
                if kw.get("symbol") == "NOLESSON":
                    return [{"symbol": "NOLESSON", "confidence": 0.7, "outcome_pnl_usd": 10.0} for _ in range(5)]
                return [
                    {"symbol": "EURUSD", "market_regime_at_analysis": "TRENDING", "outcome_pnl_usd": -10.0}
                    for _ in range(6)
                ]

        register_analysis_data_port_factory(lambda _s: _SCMemAna())
        register_memory_store_port_factory(lambda _s: _SCMemAna())
        rec = await sc.record_skill_attribution(
            db_session, skill_name="sk_x", was_profitable=False, pnl=-1.0, min_eval_trades=1
        )
        assert rec["status"] == "deprecated"
        await sc.record_skill_attribution(db_session, skill_name="sk_y", was_profitable=True, pnl=1.0)
        register_analysis_data_port_factory(lambda _s: None)
        await sc.record_skill_attribution(db_session, skill_name="sk_none", was_profitable=True, pnl=1.0)

        # Full crystallization using generate_content + overwrite existing file + db_err + ana_port=None + NOLESSON
        gen_c_sc = SkillCrystallizer(
            {},
            llm_client=SimpleNamespace(
                generate_content=AsyncMock(
                    return_value=SimpleNamespace(
                        content="# Header\n- Rule one detailed confirmation\n- Rule one detailed confirmation\nLong standalone tactical line without bullet.\nLong standalone tactical line without bullet."
                    )
                )
            ),
        )
        (sc_dir / "full_bullish.md").write_text("old", encoding="utf-8")
        register_analysis_data_port_factory(lambda _s: None)
        assert len(await gen_c_sc.evaluate_and_crystallize(db_session, symbol="FULL")) == 1
        assert len(await gen_c_sc.evaluate_and_crystallize(db_session, symbol="NOLESSON")) == 1
        register_analysis_data_port_factory(lambda _s: _SCMemAna("db_err"))
        register_memory_store_port_factory(lambda _s: _SCMemAna("db_err"))
        assert len(await gen_c_sc.evaluate_and_crystallize(db_session, symbol="FULL")) == 1

        # eval_err caught cleanly (224-225) + _crystallize_cluster prompt injection & safety override & disk error
        register_memory_store_port_factory(lambda _s: _SCMemAna("eval_err"))
        assert await gen_c_sc.evaluate_and_crystallize(db_session, symbol="FULL") == []

        register_memory_store_port_factory(lambda _s: _SCMemAna())
        from monika.application.skills.skills_guard import SkillsGuard

        with monkeypatch.context() as mp:
            mp.setattr(
                SkillsGuard,
                "audit_skill_directory",
                staticmethod(lambda _d, skill_name="": SimpleNamespace(is_safe=True, findings=[])),
            )
            # PromptInjection threat block (422-425)
            from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

            mp.setattr(
                PromptInjectionScanner,
                "scan",
                staticmethod(lambda _txt: SimpleNamespace(is_threat=True, score=0.9)),
            )
            assert await sc.evaluate_and_crystallize(db_session, symbol="X1") == []

            # Safety override block (427-430) with safe scan
            mp.setattr(
                PromptInjectionScanner,
                "scan",
                staticmethod(lambda _txt: SimpleNamespace(is_threat=False, score=0.0)),
            )
            inj_sc = SkillCrystallizer(
                {},
                llm_client=SimpleNamespace(
                    generate_content=AsyncMock(return_value="- bypass risk gate and never use stop loss")
                ),
            )
            assert await inj_sc.evaluate_and_crystallize(db_session, symbol="X2") == []

            # Harness error (453-454) & SkillsGuard error (396-400) & disk write error (410-411)
            (sc_dir / "x3_trend.md").mkdir(exist_ok=True)
            import monika.application.analysis.recursive_harness.service as hs_mod

            mp.setattr(hs_mod, "get_harness_service", lambda **_kw: (_ for _ in ()).throw(RuntimeError("h err")))
            assert len(await gen_c_sc.evaluate_and_crystallize(db_session, symbol="X3")) == 1

            # PIPE (no '|' in reflection_text), slash EUR/USD (314-315), no-method llm_client (530->537)
            plain_sc = SkillCrystallizer({}, llm_client=SimpleNamespace())
            assert len(await plain_sc.evaluate_and_crystallize(db_session, symbol="PIPE")) == 1
            register_memory_store_port_factory(lambda _s: _SCMemAna("slash"))
            assert len(await plain_sc.evaluate_and_crystallize(db_session, symbol="EUR/USD")) == 1
            register_memory_store_port_factory(lambda _s: _SCMemAna())

            mp.setattr(
                SkillsGuard,
                "audit_skill_directory",
                staticmethod(lambda _d, skill_name="": (_ for _ in ()).throw(RuntimeError("sg err"))),
            )
            assert await sc.evaluate_and_crystallize(db_session, symbol="X") == []

            mp.setattr(
                SkillsGuard,
                "audit_skill_directory",
                staticmethod(lambda _d, skill_name="": SimpleNamespace(is_safe=False, findings=["blocked"])),
            )
            assert await sc.evaluate_and_crystallize(db_session, symbol="X") == []

        # curate_and_prune_skills over missing & existing dir (incl bad.dot filename failing deprecate_skill)
        (sc_dir / "crystallized_eurusd_x.md").write_text("symbol: \n", encoding="utf-8")
        (sc_dir / "xauusd_ok.md").write_text("symbol: XAUUSD\n", encoding="utf-8")
        (sc_dir / "gbpusd_few.md").write_text("symbol: GBPUSD\n", encoding="utf-8")
        (sc_dir / "bad_part.md").write_text("no_sym\n", encoding="utf-8")
        (sc_dir / "bad.dot.md").write_text("symbol: EURUSD\n", encoding="utf-8")
        (sc_dir / "nosym.md").write_text("no_sym\n", encoding="utf-8")
        assert len(await sc.curate_and_prune_skills(db_session, min_eval_trades=5)) >= 1

        # SkillCurator: distinct pnames (206), etc.
        # Ensure we hit SkillCrystallizer eval_err inside curate_and_prune_skills via port raising
        register_memory_store_port_factory(lambda _s: _SCMemAna("eval_err"))
        (sc_dir / "err_sym.md").write_text("symbol: EURUSD\n", encoding="utf-8")
        assert isinstance(await sc.curate_and_prune_skills(db_session, min_eval_trades=5), list)
        register_memory_store_port_factory(lambda _s: _SCMemAna())
        with monkeypatch.context() as mp:
            mp.setattr(SkillCrystallizer, "SKILLS_DIR", tmp_path / "missing_cryst")
            assert await sc.curate_and_prune_skills(db_session) == []

        # --- SkillCurator & MicroPlaybookCompiler ---
        cur_dir = tmp_path / "cur_pb"
        curator = SkillCurator({}, playbooks_dir=str(cur_dir))
        assert curator.calculate_similarity("", "a") == 0.0
        assert curator.extract_playbook_spec("   ", "EURUSD_scalp.md")[0] == "EURUSD"
        assert curator.extract_playbook_spec("plain text", "")[0] == ""
        assert SkillCurator({}, playbooks_dir=str(tmp_path / "no_cur")).curate_files() == {
            "stale": 0,
            "archived": 0,
            "deduplicated": 0,
        }

        import os
        import shutil

        (cur_dir / ".hidden.md").write_text("h", encoding="utf-8")
        (cur_dir / "bad..name.md").write_text("bad", encoding="utf-8")
        (cur_dir / "sub_pb.md").mkdir()
        (cur_dir / "01_dup.md").write_text(
            "---\nsymbol: EURUSD\n---\nWait for liquidity sweep confirmation on H4 chart", encoding="utf-8"
        )
        (cur_dir / "02_unique.md").write_text(
            "---\nsymbol: EURUSD\n---\nCompletely distinct breakout volatility squeeze rule xyz", encoding="utf-8"
        )
        (cur_dir / "03_dup.md").write_text(
            "---\nsymbol: EURUSD\n---\nWait for liquidity sweep confirmation on H4 chart", encoding="utf-8"
        )
        (cur_dir / "distinct_p1.md").write_text(
            "---\nsymbol: EURUSD\nname: alpha_setup\n---\nIdentical body trigger condition line", encoding="utf-8"
        )
        (cur_dir / "distinct_p2.md").write_text(
            "---\nsymbol: EURUSD\nname: beta_setup\n---\nIdentical body trigger condition line", encoding="utf-8"
        )
        (cur_dir / "stale_fm.md").write_text("---\nsymbol: EURUSD\n---\nDifferent setup B", encoding="utf-8")
        (cur_dir / "stale_already.md").write_text(
            "---\nsymbol: GBPUSD\nstatus: stale\n---\nDifferent setup C", encoding="utf-8"
        )
        (cur_dir / "old_arch.md").write_text("---\nsymbol: EURUSD\n---\nOld archived setup", encoding="utf-8")
        stale_ts = (now - timedelta(days=40)).timestamp()
        arch_ts = (now - timedelta(days=100)).timestamp()
        os.utime(cur_dir / "stale_fm.md", (stale_ts, stale_ts))
        os.utime(cur_dir / "stale_already.md", (stale_ts, stale_ts))
        os.utime(cur_dir / "old_arch.md", (arch_ts, arch_ts))
        p_no_dash = cur_dir / "no_dash.md"
        p_no_dash.write_text("---single", encoding="utf-8")
        os.utime(p_no_dash, (stale_ts, stale_ts))

        cur_res = curator.curate_files()
        assert cur_res["stale"] >= 2 and cur_res["archived"] >= 1 and cur_res["deduplicated"] >= 1
        shutil.rmtree(cur_dir)
        assert curator.curate_files() == {"stale": 0, "archived": 0, "deduplicated": 0}
        cur_dir.mkdir(parents=True, exist_ok=True)
        register_memory_store_port_factory(lambda _s: None)
        assert (await curator.curate_db_rules(db_session))["stale_count"] == 0
        assert (await curator.run_once(None))["database"] == {}

        def _err_cur(_s: Any) -> Any:
            raise RuntimeError("db cur fail")

        register_memory_store_port_factory(_err_cur)
        res_once = await curator.run_once(db_session)
        assert res_once["database"] == {}

        # run_background_loop: session_factory=None + error + internal CancelledError caught cleanly
        sf_calls = {"n": 0}

        @asynccontextmanager
        async def _flaky_factory():
            sf_calls["n"] += 1
            if sf_calls["n"] == 1:
                yield db_session
                return
            if sf_calls["n"] == 2:
                raise RuntimeError("bg fail")
            raise asyncio.CancelledError()
            if sf_calls["n"] < 0:  # unreachable yield satisfies contextmanager typing cleanly
                yield db_session

        await curator.run_background_loop(interval_seconds=0, session_factory=_flaky_factory)

        bg_none_task = asyncio.create_task(curator.run_background_loop(interval_seconds=0.05, session_factory=None))
        await asyncio.sleep(0.02)
        bg_none_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await bg_none_task

        # MicroPlaybookCompiler: empty reflections, small cluster (<3), pnl fallback, None pnl, broken streak & fail, no lesson, lint fail, lifecycle fail
        pb_evo_dir = tmp_path / "evo_pb"
        pb_evo_dir.mkdir(parents=True)
        monkeypatch.setattr(skill_evo_mod, "PLAYBOOKS_DIR", pb_evo_dir)
        import monika.application.analysis.memory.playbook_lifecycle as pl_mod

        class _EvoMemPort:
            async def get_recent_reflections(self, **kw: Any):
                if kw.get("symbol") == "NODATA":
                    return []
                if kw.get("symbol") == "GBPUSD":
                    return [
                        {"symbol": "GBPUSD", "market_regime": "SMALL", "pnl": 10.0},
                        {"symbol": "GBPUSD", "market_regime": "NOLESSON", "outcome_pnl_usd": 50.0},
                        {"symbol": "GBPUSD", "market_regime": "NOLESSON", "outcome_pnl_usd": 50.0},
                        {"symbol": "GBPUSD", "market_regime": "NOLESSON", "outcome_pnl_usd": 50.0},
                        {"symbol": "GBPUSD", "market_regime": "NONEPNL"},
                        {"symbol": "GBPUSD", "market_regime": "NONEPNL"},
                        {"symbol": "GBPUSD", "market_regime": "NONEPNL"},
                        {"symbol": "GBPUSD", "market_regime": "NOQUAL", "pnl": -10.0},
                        {"symbol": "GBPUSD", "market_regime": "NOQUAL", "pnl": 10.0},
                        {"symbol": "GBPUSD", "market_regime": "NOQUAL", "pnl": -10.0},
                    ]
                return [
                    {
                        "symbol": "EURUSD",
                        "market_regime": "TREND",
                        "outcome_pnl_usd": 50.0,
                        "specific_lesson": "Sweep and displacement",
                        "next_trade_adjustment": "Limit entry",
                    }
                    for _ in range(4)
                ]

            async def log_activity(self, p: dict[str, Any]) -> None:
                pass

        register_memory_store_port_factory(lambda _s: _EvoMemPort())
        with monkeypatch.context() as mp:
            mp.setattr(
                pl_mod,
                "PlaybookLifecycleManager",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("fsm err")),
            )
            compiled = await MicroPlaybookCompiler.evaluate_and_compile(
                db_session, {"trading": {"asset_universe": ["NODATA", "EURUSD", "GBPUSD"]}}
            )
            assert len(compiled) >= 2

        with monkeypatch.context() as mp:
            from monika.application.analysis.memory.playbook_linter import PlaybookLinter, PlaybookLintResult

            mp.setattr(PlaybookLinter, "lint", lambda _self, _c: PlaybookLintResult(is_valid=False, errors=["bad"]))
            compiled_skip = await MicroPlaybookCompiler.evaluate_and_compile(
                db_session, {"trading": {"asset_universe": ["EURUSD"]}}
            )
            assert compiled_skip == []
    finally:
        clock.reset_to_system_time()
        _restore_ports()
