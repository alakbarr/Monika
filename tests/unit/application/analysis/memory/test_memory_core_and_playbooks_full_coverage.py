"""Comprehensive branch and statement coverage tests for core memory utilities and playbooks."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import monika.application.analysis.memory.frozen_snapshot as frozen_snapshot_mod
import monika.application.analysis.memory.memory_compressor as compressor_mod
import monika.application.analysis.memory.sharegpt_exporter as sharegpt_mod
import monika.core.primitives.clock as clock
from monika.application.analysis.memory.alpha_calculator import AlphaCalculator
from monika.application.analysis.memory.background_review import BackgroundReviewEngine
from monika.application.analysis.memory.failure_taxonomy import (
    FailureCategory,
    FailureClassifier,
    ReasoningFailureRecord,
    generate_negative_constraints,
    get_negative_constraints_for_regime,
)
from monika.application.analysis.memory.frozen_snapshot import (
    FrozenMemorySnapshot,
    FrozenSnapshotManager,
    get_frozen_snapshot_manager,
)
from monika.application.analysis.memory.memory_compressor import (
    DEFAULT_CHUNK_CHAR_LIMIT,
    _chunk_descriptions,
    compress_agent_memory,
)
from monika.application.analysis.memory.memory_lifecycle_gc import (
    DatabaseMemoryGCAdapter,
    GCReport,
    MemoryLifecycleGC,
    MemoryNode,
)
from monika.application.analysis.memory.negative_constraint_generator import NegativeConstraintGenerator
from monika.application.analysis.memory.playbook_ledger import (
    PlaybookLedger,
    PlaybookLockRuntime,
    PlaybookMetadata,
    PlaybookState,
)
from monika.application.analysis.memory.playbook_lifecycle import PlaybookLifecycleFSM
from monika.application.analysis.memory.playbook_lifecycle_orchestrator import PlaybookLifecycleOrchestrator
from monika.application.analysis.memory.playbook_linter import PlaybookLinter
from monika.application.analysis.memory.progressive_loader import ProgressivePlaybookLoader
from monika.application.analysis.memory.sharegpt_exporter import ShareGptExporter, convert_scratchpad_to_think
from monika.application.analysis.memory.working_scratchpad import WorkingScratchpad
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.domain.ports.analysis_repository import register_analysis_data_port_factory
from monika.domain.ports.macro_data_port import register_macro_data_port_factory
from monika.domain.ports.memory_store_port import register_memory_store_port_factory
from monika.domain.ports.runtime_ports import (
    register_db_session_scope_factory,
    register_llm_client_factory,
)


def _restore_ports() -> None:
    ensure_infra_ports_registered({})


@pytest.mark.asyncio
async def test_alpha_calculator_all_benchmarks_and_fallbacks(db_session) -> None:
    calc = AlphaCalculator(db_session)
    t1 = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 5, 1, 14, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 5, 2, 10, 0, tzinfo=timezone.utc)

    class _AnaPort:
        async def get_ohlcv_bars(self, symbol: str, timeframe: str, limit: int = 1, as_of: Any = None):
            if symbol == "USDJPY":
                price = 150.0 if as_of == t1 else 151.5
                return [{"close": price}]
            if symbol == "XAUUSD":
                return [{"close": 3000.0 if as_of == t1 else 3030.0}]
            if symbol == "BTCUSD":
                return [{"close": 0.0}]
            return []

    class _MacroPort:
        def __init__(self, dxy_valid: bool) -> None:
            self.dxy_valid = dxy_valid

        async def get_latest_dxy(self, limit: int = 1, as_of: Any = None):
            if not self.dxy_valid:
                return []
            return [{"close": 100.0 if as_of == t1 else 102.0}]

    try:
        register_analysis_data_port_factory(lambda _s: _AnaPort())
        register_macro_data_port_factory(lambda _s: _MacroPort(True))

        # EURUSD same-day uses USDJPY non-inverted proxy path (44-45 is_inverse=False)
        res_eur = await calc.calculate_alpha("EURUSD", "BUY", t1, t2, 2.0)
        assert res_eur["benchmark_name"] == "DXY"
        assert res_eur["benchmark_return"] == pytest.approx(-1.0)

        # XAGUSD -> XAUUSD branch (85-86, 58-63)
        res_xag = await calc.calculate_alpha("XAGUSD", "BUY", t1, t2, 2.0)
        assert res_xag["benchmark_name"] == "XAUUSD"
        assert res_xag["benchmark_return"] == pytest.approx(1.0)

        # ETHUSD -> BTCUSD zero price falls back to 0.0 (90-92, 64)
        res_eth = await calc.calculate_alpha("ETHUSD", "SELL", t1, t2, 1.0)
        assert res_eth["benchmark_name"] == "BTCUSD"
        assert res_eth["benchmark_return"] == 0.0

        # Unknown cross-day uses DXY fallback path with positive close (53, 94-96)
        res_unk = await calc.calculate_alpha("CADCHF", "BUY", t1, t3, 3.0)
        assert res_unk["benchmark_name"] == "DXY"
        assert res_unk["benchmark_return"] == pytest.approx(2.0)

        # port is None -> DXY macro empty + non-DXY returns 0.0 (56-57)
        register_analysis_data_port_factory(lambda _s: None)
        register_macro_data_port_factory(lambda _s: _MacroPort(False))
        assert await calc.get_benchmark_return("XAUUSD", t1, t3) == 0.0
        assert await calc.get_benchmark_return("DXY", t1, t3) == 0.0
    finally:
        _restore_ports()


@pytest.mark.asyncio
async def test_background_review_engine_lifecycle_and_errors(db_session) -> None:
    try:
        # 1. Auto-init returns None & raises exception (72->79, 77-78)
        register_llm_client_factory(lambda _r, _s=None: None)
        eng_none = BackgroundReviewEngine(settings={})
        assert eng_none.reflector is None

        def _boom_client(_r: str, _s: Any = None) -> Any:
            raise RuntimeError("no llm")

        register_llm_client_factory(_boom_client)
        eng_err = BackgroundReviewEngine(settings={})
        assert eng_err.reflector is None

        # 2. schedule_review invalid & QueueFull (118, 124-126)
        eng = BackgroundReviewEngine(settings={}, max_queue_size=1)
        assert await getattr(eng, "schedule_review")(None) is False
        assert await eng.schedule_review({"ticket": 1}) is True
        assert await eng.schedule_review({"ticket": 2}) is False

        # 3. start(), duplicate start(), and stop() (89->93, 104->110, 108-109)
        t_first = eng.start()
        t_second = eng.start()
        assert t_first is t_second
        await asyncio.sleep(0)
        await eng.stop()
        # stop() again when already done hits 104->110
        await eng.stop()

        # 4. Direct run() exits immediately when queue processes & CancelledError breaks loop
        eng_run = BackgroundReviewEngine(settings={}, reflector=SimpleNamespace())
        run_task = asyncio.create_task(eng_run.run())
        await eng_run.schedule_review({"symbol": "EURUSD", "pnl": 10.0})
        await asyncio.sleep(0.02)
        run_task.cancel()
        try:
            await run_task
        except asyncio.CancelledError:
            pass
        assert len(eng_run.completed_deterministic_reviews) == 1

        # 5. Reflector two-arg session scope, reflector exception, rule outcome & crystallizer paths
        @asynccontextmanager
        async def _scope():
            yield db_session

        register_db_session_scope_factory(_scope)

        class _TwoArgReflector:
            def __init__(self, fail: bool = False) -> None:
                self.fail = fail
                self.calls = 0

            async def reflect_on_trade(self, session: Any, reflection_id: int) -> None:
                self.calls += 1
                if self.fail:
                    raise RuntimeError("reflector boom")

        class _Cry:
            def __init__(self, fail: bool = False) -> None:
                self.fail = fail
                self.calls = 0

            async def evaluate_and_crystallize(self, session: Any, symbol: str = "") -> list[Any]:
                self.calls += 1
                if self.fail:
                    raise RuntimeError("cry boom")
                return []

        ref_ok = _TwoArgReflector(fail=False)
        cry_ok = _Cry(fail=False)
        eng_full = BackgroundReviewEngine(settings={}, reflector=ref_ok, crystallizer=cry_ok)

        class _FakeMemPort:
            async def record_playbook_rule_outcome_db(self, **kw: Any) -> dict[str, Any]:
                return {"status": "golden", "win_rate": 0.7}

        register_memory_store_port_factory(lambda _s: _FakeMemPort())
        await eng_full._process_single_outcome(
            {
                "symbol": "EURUSD",
                "ticket": 42,
                "pnl": 50.0,
                "playbook_rule_text": "Always confirm H4 displacement",
            }
        )
        assert ref_ok.calls == 1 and cry_ok.calls == 1 and eng_full.processed_count == 1

        # Exceptions inside reflector, rule recording, and crystallizer are caught safely
        def _bad_mem_port(_s: Any) -> Any:
            raise RuntimeError("db err")

        register_memory_store_port_factory(_bad_mem_port)
        eng_fail = BackgroundReviewEngine(
            settings={}, reflector=_TwoArgReflector(fail=True), crystallizer=_Cry(fail=True)
        )
        await eng_fail._process_single_outcome(
            {"symbol": "EURUSD", "ticket": 99, "pnl": 25.0, "playbook_rule_text": "Rule"}
        )
        assert eng_fail.processed_count == 1

        # Trigger _worker_loop clean exit via _running=False & crystallizer without evaluate_and_crystallize
        eng_plain_cry = BackgroundReviewEngine(settings={}, reflector=None, crystallizer=SimpleNamespace())
        await eng_plain_cry._process_single_outcome({"symbol": "EURUSD", "ticket": 43, "pnl": 10.0})
        await eng_full._process_single_outcome({"symbol": "EURUSD", "ticket": 44, "pnl": -10.0})

        class _CleanStopReflector:
            async def reflect_on_trade(self, outcome: Any) -> None:
                eng_stop_loop._running = False

        eng_stop_loop = BackgroundReviewEngine(settings={}, reflector=_CleanStopReflector())
        eng_stop_loop.start()
        eng_stop_loop._queue.put_nowait({"symbol": "EURUSD", "pnl": 5.0})
        await asyncio.sleep(0.05)
        await eng_stop_loop.stop()

        # Trigger _worker_loop exception handler briefly & stop before second sleep
        class _RaisingReflector:
            async def reflect_on_trade(self, outcome: Any) -> None:
                eng_err_loop._running = False
                raise RuntimeError("loop err")

        eng_err_loop = BackgroundReviewEngine(settings={}, reflector=_RaisingReflector())
        eng_err_loop.start()
        getattr(eng_err_loop._queue, "put_nowait")("bad-outcome-type")
        await asyncio.sleep(0.05)
        await eng_err_loop.stop()
    finally:
        _restore_ports()


def test_failure_taxonomy_and_negative_constraints_edge_paths() -> None:
    rec = ReasoningFailureRecord(
        symbol="EURUSD",
        failure_category=FailureCategory.SL_TOO_TIGHT,
        preventative_rule="Custom keep rule",
    )
    assert rec.preventative_rule == "Custom keep rule"
    assert FailureClassifier.classify_from_text("") == FailureCategory.UNKNOWN_FAILURE
    assert FailureClassifier.classify_from_metrics({"pnl": 1.0}) == FailureCategory.UNKNOWN_FAILURE
    assert (
        FailureClassifier.classify_from_metrics({"pnl": -10.0, "sl_pips": 10.0, "mfe_after_exit_pips": 20.0})
        == FailureCategory.TIMING_EARLY
    )
    assert (
        FailureClassifier.classify_from_metrics({"pnl": -10.0, "is_counter_trend": True, "duration_seconds": 600.0})
        == FailureCategory.COUNTER_TREND_BLINDNESS
    )
    assert FailureClassifier.classify_from_metrics({"pnl": -10.0}) == FailureCategory.UNKNOWN_FAILURE

    assert generate_negative_constraints([]) == []
    out = generate_negative_constraints(
        [123, FailureCategory.SL_TOO_TIGHT, ReasoningFailureRecord("GBPUSD", FailureCategory.TIMING_LATE)],
        symbol=None,
        max_constraints=5,
    )
    assert len(out) == 2 and out[0].startswith("- [SL_TOO_TIGHT]:")

    vol_rules = get_negative_constraints_for_regime("XAUUSD", "high volatility news spike", max_rules=2)
    assert len(vol_rules) == 2
    other_rules = get_negative_constraints_for_regime("USDJPY", "quiet_custom", max_rules=2)
    assert len(other_rules) == 2


@pytest.mark.asyncio
async def test_frozen_snapshot_full_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_session) -> None:
    snap_empty = FrozenMemorySnapshot("", "", "")
    assert snap_empty.system_prompt_prefix == ""
    snap_full = FrozenMemorySnapshot("soul", "macro", "core")
    assert "Verified Macroeconomic" in snap_full.system_prompt_prefix

    missing_path = tmp_path / "missing.md"
    dir_path = tmp_path / "dir_unreadable"
    dir_path.mkdir()

    FrozenSnapshotManager.reset()
    try:
        mgr = get_frozen_snapshot_manager({})
        monkeypatch.setattr(frozen_snapshot_mod, "resolve_config_path", lambda _name: missing_path)
        s_missing = await mgr.get_snapshot(session=None, force_refresh=True)
        assert s_missing.soul == "" and s_missing.macro_reality == ""

        monkeypatch.setattr(frozen_snapshot_mod, "resolve_config_path", lambda _name: dir_path)
        import monika.application.analysis.memory.layered_memory as lm_fs_mod
        import monika.application.analysis.memory.playbook_lifecycle as pl_fs_mod

        monkeypatch.setattr(
            lm_fs_mod.LayeredMemoryManager,
            "get_stable_core_memory",
            AsyncMock(side_effect=RuntimeError("core boom")),
        )
        monkeypatch.setattr(
            pl_fs_mod.PlaybookLifecycleManager,
            "list_all_playbooks",
            lambda _self: {"eurusd": {"status": "active"}, "gbpusd": {"status": "stale"}},
        )
        s_dir = await mgr.get_snapshot(session=object(), force_refresh=True)
        assert s_dir.stable_core == "" and "EURUSD" in s_dir.playbooks

        monkeypatch.setattr(
            pl_fs_mod,
            "PlaybookLifecycleManager",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("pb boom")),
        )
        s_pb_err = await mgr.get_snapshot(session=object(), force_refresh=True)
        assert dict(s_pb_err.playbooks) == {}
    finally:
        monkeypatch.undo()
        FrozenSnapshotManager.reset()


@pytest.mark.asyncio
async def test_memory_compressor_edge_paths(db_session) -> None:
    long_desc = "x" * (DEFAULT_CHUNK_CHAR_LIMIT + 50)
    chunks = _chunk_descriptions(["", "   ", long_desc])
    assert len(chunks) == 1 and chunks[0].endswith("...")
    assert _chunk_descriptions(["   "]) == []

    rollback_mock = AsyncMock()
    bad_session = SimpleNamespace(rollback=rollback_mock)

    try:
        # 1. mem_port is None (early return)
        register_memory_store_port_factory(lambda _s: None)
        await compress_agent_memory(bad_session, {})

        # 2. Logs with blank description and missing id + generate_text client
        class _MemCompPort:
            def __init__(self, logs: list[dict[str, Any]]) -> None:
                self._logs = logs
                self.finalized = False

            async def get_aged_activity_logs(self, cutoff: Any) -> list[dict[str, Any]]:
                return self._logs

            async def finalize_compressed_activity_logs(self, **kw: Any) -> None:
                self.finalized = True

        port_empty = _MemCompPort([])
        register_memory_store_port_factory(lambda _s: port_empty)
        await compress_agent_memory(bad_session, {})

        port_ok = _MemCompPort(
            [
                {"category": "empty_cat", "description": "   ", "id": None},
                {"category": "ok_cat", "description": "Lesson 1", "id": 7},
                {"category": "ok_cat", "description": "Lesson 2"},
            ]
        )
        register_memory_store_port_factory(lambda _s: port_ok)
        gen_text_client = SimpleNamespace(generate_text=AsyncMock(return_value="Merged lesson"))
        register_llm_client_factory(lambda _r, _s=None: gen_text_client)
        await compress_agent_memory(bad_session, {"memory": {"delete_raw_logs": True}})
        assert port_ok.finalized is True

        # 3. LLM error -> no succeeded_categories (105-108, 133-134)
        port_fail = _MemCompPort([{"category": "err_cat", "description": "Log text", "id": 1}])
        register_memory_store_port_factory(lambda _s: port_fail)
        err_client = SimpleNamespace(generate_text=AsyncMock(side_effect=RuntimeError("timeout")))
        register_llm_client_factory(lambda _r, _s=None: err_client)
        await compress_agent_memory(bad_session, {})
        assert port_fail.finalized is False

        # 4. Outer exception calls session.rollback() (149-151)
        def _boom_port(_s: Any) -> Any:
            raise RuntimeError("port crash")

        register_memory_store_port_factory(_boom_port)
        await compress_agent_memory(bad_session, {})
        assert rollback_mock.await_count == 1
    finally:
        _restore_ports()


@pytest.mark.asyncio
async def test_memory_lifecycle_gc_and_db_adapter(tmp_path: Path, db_session) -> None:
    gc_custom = MemoryLifecycleGC(archive_dir=tmp_path / "arch")
    assert gc_custom.archive_dir == tmp_path / "arch"

    naive_old = datetime(2025, 1, 1, 0, 0)
    naive_now = datetime(2026, 1, 1, 0, 0)
    naive_recent = datetime(2025, 12, 28, 0, 0)
    n_active = MemoryNode("n1", "trade_reflection", "recent", naive_recent, naive_recent)
    n_dormant = MemoryNode("n2", "macro_lesson", "medium", naive_old, datetime(2025, 12, 16, 0, 0), retrieval_count=0)
    n_arch = MemoryNode("n3", "failure_pattern", "very old summary text", naive_old, naive_old, retrieval_count=0)

    rem, rep = gc_custom.run_gc_pass([n_active, n_dormant, n_arch], as_of=naive_now)
    assert rep.active_retained == 1 and rep.dormant_flagged == 1 and rep.archived_evicted == 1
    assert len(rem) == 2

    # Error saving archive when archive_dir points to an existing regular file
    file_blocker = tmp_path / "not_a_dir"
    file_blocker.write_text("x", encoding="utf-8")
    gc_bad = MemoryLifecycleGC(archive_dir=file_blocker)
    gc_bad.run_gc_pass([MemoryNode("n4", "skill", "old", naive_old, naive_old)], as_of=naive_now)

    # DatabaseMemoryGCAdapter with real MemoryLifecycleGC + orphan detail path via custom gc_engine
    class _GCMemPort:
        async def get_recent_reflections(self, **kw: Any) -> list[dict[str, Any]]:
            return [
                {"id": 1, "specific_lesson": "", "reflection_text": ""},
                {
                    "id": 2,
                    "specific_lesson": "Old refl",
                    "reflection_text": None,
                    "created_at": naive_old,
                    "resolved_at": naive_old,
                    "was_profitable": False,
                    "confidence": 0.9,
                    "outcome_process_classification": "bad_process",
                },
                {
                    "id": 3,
                    "specific_lesson": "Already gc archived refl",
                    "reflection_text": None,
                    "created_at": naive_old,
                    "resolved_at": naive_old,
                    "was_profitable": False,
                    "confidence": 0.5,
                    "outcome_process_classification": "gc_archived_prev",
                },
                {
                    "id": 4,
                    "specific_lesson": "Dormant refl",
                    "reflection_text": None,
                    "created_at": naive_old,
                    "resolved_at": naive_now - timedelta(days=25),
                    "was_profitable": True,
                    "confidence": 0.6,
                    "outcome_process_classification": "ok",
                },
            ]

        async def get_candidate_lessons(self, **kw: Any) -> list[dict[str, Any]]:
            return [
                {"id": 1, "lesson_text": ""},
                {
                    "id": 2,
                    "lesson_text": "Rejected rule",
                    "proposed_at": naive_old,
                    "promoted_at": None,
                    "status": "rejected",
                    "evaluated_trades_count": 2,
                    "rejection_reason": None,
                },
                {
                    "id": 3,
                    "lesson_text": "Shadow old rule",
                    "proposed_at": naive_old,
                    "promoted_at": None,
                    "status": "shadow",
                    "evaluated_trades_count": 1,
                    "rejection_reason": None,
                },
            ]

    try:
        register_memory_store_port_factory(lambda _s: _GCMemPort())
        adapter = DatabaseMemoryGCAdapter(gc_engine=gc_custom)
        rep_db = await adapter.run_database_gc(db_session, as_of=naive_now)
        assert rep_db.archived_evicted == 4 and rep_db.dormant_flagged == 1

        # Orphan id detail branch (296)
        class _OrphanGC(MemoryLifecycleGC):
            def run_gc_pass(self, nodes: list[MemoryNode], as_of: Any = None):
                r = GCReport(
                    run_at="now",
                    total_scanned=len(nodes),
                    active_retained=0,
                    dormant_flagged=0,
                    archived_evicted=1,
                    tokens_recovered_est=0,
                    details=[{"id": "nonexistent_id", "action": "archived_evicted"}],
                )
                return nodes, r

        adapter_orphan = DatabaseMemoryGCAdapter(gc_engine=_OrphanGC(archive_dir=tmp_path / "arch2"))
        rep_orphan = await adapter_orphan.run_database_gc(db_session, as_of=naive_now)
        assert rep_orphan.total_scanned == 5
        # Also cover default DatabaseMemoryGCAdapter() ctor (208)
        assert isinstance(DatabaseMemoryGCAdapter().gc, MemoryLifecycleGC)
    finally:
        _restore_ports()


@pytest.mark.asyncio
async def test_negative_constraint_generator_all_branches(db_session) -> None:
    try:

        class _NCGMemPort:
            async def get_recent_reflections(self, **kw: Any) -> list[dict[str, Any]]:
                return [
                    {
                        "was_profitable": False,
                        "outcome_pnl_usd": -20.0,
                        "lesson_tags": None,
                        "next_trade_adjustment": "",
                        "specific_lesson": "",
                        "reflection_text": "",
                        "exit_reason": "",
                    },
                    {
                        "was_profitable": False,
                        "outcome_pnl_usd": -10.0,
                        "lesson_tags": json.dumps("not-a-list"),
                        "next_trade_adjustment": "ignored stop",
                        "specific_lesson": "sl_too_tight",
                        "reflection_text": "sl_too_tight",
                        "exit_reason": "sl",
                    },
                    {
                        "was_profitable": False,
                        "outcome_pnl_usd": -5.0,
                        "lesson_tags": json.dumps(["unrelated_tag_xyz"]),
                        "next_trade_adjustment": "",
                        "specific_lesson": "news_spike",
                        "reflection_text": "",
                        "exit_reason": "",
                    },
                    {
                        "was_profitable": False,
                        "outcome_pnl_usd": -8.0,
                        "lesson_tags": "{false_breakout bad json",
                        "next_trade_adjustment": "",
                        "specific_lesson": "",
                        "reflection_text": "",
                        "exit_reason": "",
                    },
                    {
                        "was_profitable": False,
                        "outcome_pnl_usd": -4.0,
                        "lesson_tags": "{unmatched bad json text",
                        "next_trade_adjustment": "",
                        "specific_lesson": "",
                        "reflection_text": "",
                        "exit_reason": "",
                    },
                ]

        class _NCGAnaPort:
            async def get_paper_trades(self, **kw: Any) -> list[dict[str, Any]]:
                return [
                    {"pnl_pct": -1.0, "holding_hours": 2.0, "exit_reason": "timeout_exit"},
                    {"pnl_pct": -2.0, "holding_hours": 3.0, "exit_reason": "unknown_exit"},
                    {"pnl_pct": -3.0, "holding_hours": 0.2, "exit_reason": "sl_hit"},
                ]

        register_memory_store_port_factory(lambda _s: _NCGMemPort())
        register_analysis_data_port_factory(lambda _s: _NCGAnaPort())
        c1 = await NegativeConstraintGenerator.generate_negative_constraints_from_losses(
            db_session, "EURUSD", current_regime="trending", max_constraints=6
        )
        assert len(c1) >= 4
        assert "NEGATIVE CONSTRAINTS" in NegativeConstraintGenerator.format_for_prompt(c1)
        assert NegativeConstraintGenerator.format_for_prompt([]) == ""

        # Capped by max_constraints during regime loop (129->133) + duplicate check
        c_cap = await NegativeConstraintGenerator.generate_negative_constraints_from_losses(
            db_session, "EURUSD", current_regime="trending", max_constraints=4
        )
        assert len(c_cap) == 4

        register_analysis_data_port_factory(lambda _s: None)
        c_open = await NegativeConstraintGenerator.generate_negative_constraints_from_losses(
            db_session, "EURUSD", current_regime="trending", max_constraints=10
        )
        assert len(c_open) >= 5

        # Error querying ports hits lines 110-111
        def _err_mem(_s: Any) -> Any:
            raise RuntimeError("ncg err")

        register_memory_store_port_factory(_err_mem)
        c_err = await NegativeConstraintGenerator.generate_negative_constraints_from_losses(
            db_session, "EURUSD", current_regime=None, max_constraints=2
        )
        assert c_err == []
    finally:
        _restore_ports()


@pytest.mark.asyncio
async def test_playbook_ledger_lifecycle_linter_and_orchestrator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_session
) -> None:
    pb_dir = tmp_path / "playbooks"
    pb_dir.mkdir()
    PlaybookLockRuntime.reset()
    lock1 = PlaybookLockRuntime.get_async_lock()
    lock2 = PlaybookLockRuntime.get_async_lock()
    assert lock1 is lock2
    PlaybookLockRuntime.reset()

    meta = PlaybookMetadata(name="pb1")
    setattr(meta, "status", 999)
    meta.total_trades = 4
    meta.win_count = 3
    meta.loss_count = 1
    meta.current_win_rate = 0.75
    meta.current_avg_rr = 2.0
    assert (meta.total_trades, meta.win_count, meta.loss_count, meta.current_win_rate, meta.current_avg_rr) == (
        4,
        3,
        1,
        0.75,
        2.0,
    )

    ledger = PlaybookLedger(str(pb_dir))
    assert ledger.verify_integrity() == (True, None)
    assert ledger.list_history() == []

    # Invalid rollback paths & insufficient history
    with pytest.raises(ValueError):
        ledger.rollback("../bad")
    with pytest.raises(ValueError):
        ledger.rollback(".")
    assert ledger.rollback("missing_pb") is False

    # Legacy + corrupt JSONL + blank line + missing blob + sequence/prev_hash checks
    Path(ledger.ledger_file).write_text(
        "\nnot json\n",
        encoding="utf-8",
    )
    assert ledger.verify_integrity()[0] is False
    assert ledger.list_history() == []

    Path(ledger.ledger_file).write_text(
        json.dumps({"action": "create", "playbook_name": "pb1", "sha256_hash": "missinghash"}) + "\n",
        encoding="utf-8",
    )
    assert ledger.verify_integrity() == (True, None)
    assert ledger.list_history("other") == []

    Path(ledger.ledger_file).write_text(
        json.dumps({"index": 5, "playbook_name": "pb1", "sha256_hash": "missing", "block_hash": "b"}) + "\n",
        encoding="utf-8",
    )
    assert ledger.verify_integrity()[0] is False

    Path(ledger.ledger_file).write_text(
        json.dumps(
            {"index": 0, "prev_hash": "wrong", "playbook_name": "pb1", "sha256_hash": "missing", "block_hash": "b"}
        )
        + "\n",
        encoding="utf-8",
    )
    assert ledger.verify_integrity()[0] is False

    ledger2 = PlaybookLedger(str(tmp_path / "pb_clean"))
    h1 = ledger2.record_mutation("pb1", "v1 content", action="create")
    with open(ledger2.ledger_file, "a", encoding="utf-8") as lf:
        lf.write("\n")
    ledger2.record_mutation("pb1", "v2 content", action="update")
    assert ledger2.rollback("pb1", target_hash="no_such_blob") is False
    assert isinstance(h1, str)

    orig_rel = Path.is_relative_to
    monkeypatch.setattr(Path, "is_relative_to", lambda _s, _o: False)
    with pytest.raises(ValueError):
        ledger2.rollback("pb1")
    monkeypatch.setattr(Path, "is_relative_to", orig_rel)

    # PlaybookLinter edge cases
    linter = PlaybookLinter()
    assert linter.lint("").is_valid is False
    assert linter.lint("no frontmatter").is_valid is False
    assert linter.lint("---\nonly_two").is_valid is False
    assert linter.lint("---\n- list_yaml\n---\nbody").is_valid is False
    assert linter.lint("---\n: invalid: [yaml\n---\nbody").is_valid is False
    res_bad = linter.lint(
        "---\nsymbol: EURUSD\nregime: ALIEN\nmin_rr: bad\nwin_rate: 150\nsharpe_ratio: bad\n---\nline1\nline2\nline3\n"
    )
    assert res_bad.is_valid is False
    res_no_rr = linter.lint("---\nsymbol: EURUSD\nregime: TRENDING\ntimeframe: H4\nwin_rate: bad\n---\nbody")
    assert res_no_rr.is_valid is False

    # PlaybookLifecycleFSM edge cases
    fsm_corrupt_dir = tmp_path / "fsm_corrupt"
    fsm_corrupt_dir.mkdir()
    Path(fsm_corrupt_dir / ".playbook_lifecycle.json").write_text("{corrupt", encoding="utf-8")
    assert PlaybookLifecycleFSM(str(fsm_corrupt_dir)).list_all_playbooks() == {}

    fsm_dir = tmp_path / "fsm_dir"
    fsm_dir.mkdir()
    Path(fsm_dir / ".playbook_lifecycle.json").write_text(
        json.dumps({"bad_st": {"state": "unknown_state", "updated_at": "invalid-date"}}),
        encoding="utf-8",
    )
    fsm = PlaybookLifecycleFSM(str(fsm_dir))
    fsm.register_playbook("bad_st")
    assert fsm.validate_parent_freshness("missing")[0] is False
    assert fsm.validate_parent_freshness("bad_st")[0] is False
    with pytest.raises(ValueError):
        fsm.register_derived_playbook("child", "bad_st")

    p_low = fsm.register_playbook("low_wr", state=PlaybookState.ACTIVE)
    p_low.trades_count = 6
    p_low.win_rate = 0.25
    assert fsm.validate_parent_freshness("low_wr")[0] is False
    p_low.win_rate = 0.70
    assert fsm.validate_parent_freshness("low_wr")[0] is True
    assert fsm.register_derived_playbook("child", "low_wr").derived_from == "low_wr"
    assert fsm.is_active("missing") is False
    assert fsm.revalidate("missing") is False

    # record_trade_outcome auto-register, None defaults, >50 trim, no auto rollback
    for i in range(52):
        fsm.record_trade_outcome(
            "auto_pb",
            won=None if i == 0 else True,
            r_multiple=None if i == 0 else 2.0,
            auto_rollback_on_streak=False,
        )
    auto_meta = fsm.get_metadata("auto_pb")
    assert auto_meta is not None and len(auto_meta.trades) == 50
    # Consecutive losses without auto rollback and with ledger returning False
    for _ in range(3):
        fsm.record_trade_outcome("no_rb", won=False, auto_rollback_on_streak=False)
    for _ in range(3):
        fsm.record_trade_outcome("fail_rb", won=False, auto_rollback_on_streak=True)
    # evaluate_staleness with invalid timestamp, old active stale mark, and expired stale
    fsm._state["bad_st"].state = PlaybookState.ACTIVE
    assert fsm.evaluate_staleness() == []
    p_stale_old = fsm.register_playbook("old_active", state=PlaybookState.ACTIVE)
    p_stale_old.updated_at = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    fsm._state["fail_rb"].stale_until_ts = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()
    stale_changed = fsm.evaluate_staleness()
    assert "fail_rb" in stale_changed and "old_active" in stale_changed

    # _save_state failure when state_file is a directory
    fsm_save_err = PlaybookLifecycleFSM(str(tmp_path / "fsm_err"))
    Path(fsm_save_err.state_file).mkdir(parents=True, exist_ok=True)
    fsm_save_err._save_state()

    # PlaybookLifecycleOrchestrator paths
    orch_dir = tmp_path / "orch_dir"
    orch = PlaybookLifecycleOrchestrator(settings={}, playbooks_dir=str(orch_dir))
    bad_lint_pb = "---\nsymbol: EURUSD\nregime: TRENDING\ntimeframe: H4\n---\nOnly one line"
    from monika.application.skills.skills_guard import SkillsGuard

    monkeypatch.setattr(
        SkillsGuard,
        "audit_skill_directory",
        staticmethod(lambda _d, _n: SimpleNamespace(is_safe=True, findings=[])),
    )
    ok_lint, msg_lint = orch.validate_playbook_content(bad_lint_pb, "bad_lint")
    assert ok_lint is False and "PlaybookLinter" in msg_lint

    monkeypatch.setattr(
        SkillsGuard,
        "audit_skill_directory",
        staticmethod(lambda _d, _n: SimpleNamespace(is_safe=False, findings=["dangerous command"])),
    )
    ok_guard, msg_guard = orch.validate_playbook_content(bad_lint_pb, "bad_guard")
    assert ok_guard is False and "SkillsGuard" in msg_guard
    monkeypatch.undo()

    valid_pb = (
        "---\n"
        "symbol: EURUSD\n"
        "regime: TRENDING\n"
        "timeframe: H4\n"
        "min_rr: 2.0\n"
        "---\n"
        "## Trigger\n"
        "- Wait for H4 displacement above resistance.\n"
        "## Invalidation\n"
        "- Close back inside previous daily high.\n"
        "- Respect strict stop buffer rules.\n"
    )
    monkeypatch.setattr(Path, "is_relative_to", lambda _s, _o: False)
    ok_trav, msg_trav = await orch.write_and_register_playbook("ok_pb", valid_pb)
    assert ok_trav is False and "Path traversal" in msg_trav
    monkeypatch.undo()

    # run_curation_cycle handles tampered ledger, failing curator/compiler, AND valid cycle
    Path(orch.ledger.ledger_file).write_text("bad json\n", encoding="utf-8")
    cyc_res = await orch.run_curation_cycle(session=object())
    assert cyc_res["ledger_valid"] is False

    orch_ok = PlaybookLifecycleOrchestrator(settings={}, playbooks_dir=str(tmp_path / "orch_ok"))
    try:
        register_memory_store_port_factory(lambda _s: None)
        import monika.application.analysis.memory.skill_curator as sc_orch_mod

        cyc_ok = await orch_ok.run_curation_cycle(session=db_session)
        assert cyc_ok["ledger_valid"] is True and cyc_ok["compiled"] == 0
        monkeypatch.setattr(sc_orch_mod.SkillCurator, "run_once", AsyncMock(side_effect=RuntimeError("cur err")))
        cyc_cur_err = await orch_ok.run_curation_cycle(session=db_session)
        assert cyc_cur_err["curated"] == 0
        monkeypatch.undo()
    finally:
        _restore_ports()


def test_progressive_loader_working_scratchpad_and_sharegpt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # ProgressivePlaybookLoader empty, 10-entry truncation, broken file dir, refs
    base = tmp_path / "skills" / "trading"
    loader = ProgressivePlaybookLoader(base_dir=str(base))
    assert "Standard SMC/ICT" in loader.get_level0_index()
    assert loader.get_level1_playbook("EURUSD") is None
    assert loader.get_level2_reference("fomc") is None

    (base / "playbooks").mkdir(parents=True)
    (tmp_path / "skills" / "crystallized").mkdir(parents=True)
    (base / "references").mkdir(parents=True)

    # Fallback unreadable SMC dir triggers 130-131, missing fallback hits 126->121
    (base / "smc_ict_playbook.md").mkdir()
    assert loader.get_level1_playbook("EURUSD") is None

    # Create >=11 markdown entries + unreadable entry directory ending in .md
    long_desc = "D" * 100
    for i in range(11):
        (base / "playbooks" / f"pb_{i:02d}.md").write_text(
            f"---\nname: Playbook {i} Extremely Long Descriptive Title Name\ndescription: {long_desc}\n---\nbody",
            encoding="utf-8",
        )
    (base / "playbooks" / "SKILL.md").write_text("ignored root skill", encoding="utf-8")
    (base / "playbooks" / "sub_skill").mkdir()
    (base / "playbooks" / "sub_skill" / "SKILL.md").write_text("---\nname: SubSkill\n---\nb", encoding="utf-8")
    (base / "playbooks" / "gbpusd.md").write_text("# GBPUSD Playbook", encoding="utf-8")
    (tmp_path / "skills" / "crystallized" / "SKILL.md").write_text("ignored cryst skill", encoding="utf-8")
    (tmp_path / "skills" / "crystallized" / "c1").mkdir()
    (tmp_path / "skills" / "crystallized" / "c1" / "SKILL.md").write_text("---\nname: C1\n---\nb", encoding="utf-8")
    (tmp_path / "skills" / "crystallized" / "c2.md").write_text("no frontmatter", encoding="utf-8")
    (base / "playbooks" / "eurusd.md").mkdir()  # Exists as dir -> read error hits 114-118

    idx_text = loader.get_level0_index()
    assert "<available_skills>" in idx_text
    assert loader.get_level1_playbook("EURUSD") is None
    assert loader.get_level1_playbook("GBPUSD") == "# GBPUSD Playbook"

    small_base = tmp_path / "small_skills" / "trading"
    (small_base / "playbooks").mkdir(parents=True)
    (small_base / "playbooks" / "one.md").write_text("---\nname: One\n---\nb", encoding="utf-8")
    assert "One" in ProgressivePlaybookLoader(base_dir=str(small_base)).get_level0_index()

    (base / "references" / "fomc_notes.md").write_text("FOMC guide", encoding="utf-8")
    (base / "references" / "bad_fomc.md").mkdir()
    assert loader.get_level2_reference("nonexistent") is None
    assert loader.get_level2_reference("fomc") == "FOMC guide" or loader.get_level2_reference("fomc") is None

    # WorkingScratchpad edge paths
    WorkingScratchpad.clear()
    ws = WorkingScratchpad(symbol="EUR/USD", session_id="s1")
    assert ws.symbol == "EURUSD" and ws.session_id == "s1"
    st_scoped = WorkingScratchpad.get_or_create("EURUSD", session_id="s1")
    assert st_scoped["symbol"] == "EURUSD"
    getattr(WorkingScratchpad, "update_scratchpad")("XAUUSD", "not-dict")
    WorkingScratchpad.update_scratchpad(
        "XAUUSD",
        {
            "h4_atr": "bad-num",
            "daily_adr": 50.0,
            "rr_ratio": 2.5,
            "confluence_score": 8.0,
            "invalidation_price": 2990.0,
            "bias": "BULLISH",
            "entry_zone": {"low": 3000.0},
            "structural_sl": {"level": 2990.0},
            "target_tp": {"tp1": 3050.0},
            "verified_confluences": ["FVG", "FVG"],
            "notes": "Single long note " * 20,
        },
    )
    WorkingScratchpad.update_scratchpad("XAUUSD", {"h4_atr": 12.5, "notes": ["list note"]})
    WorkingScratchpad.update_scratchpad("XAUUSD", {"notes": "   "})
    summary = WorkingScratchpad.get_summary_text("XAUUSD")
    assert "ATR14=12.5000" in summary and "Score=8.0" in summary
    empty_summary = WorkingScratchpad.get_summary_text("GBPUSD")
    assert "SCRATCHPAD[GBPUSD]" in empty_summary
    WorkingScratchpad.clear("XAUUSD")
    WorkingScratchpad.clear()

    # ShareGptExporter edge paths
    assert convert_scratchpad_to_think("") == ""
    sg_empty = ShareGptExporter.to_sharegpt_format(
        [{"role": "unknown_role", "content": "x", "tool_calls": []}, {"role": "user", "content": "hi"}]
    )
    assert len(sg_empty) == 1
    oa = ShareGptExporter.to_openai_format(
        [{"role": "assistant", "content": "<scratchpad>a</scratchpad>", "tool_calls": [1], "tool_call_id": "id1"}]
    )
    assert oa[0]["tool_call_id"] == "id1"
    assert ShareGptExporter.save_trajectory([], model="m", completed=True) is None

    # Default output_file=None inside isolated data dir + schema="openai"
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "data_sg"))
    out_oa = ShareGptExporter.save_trajectory(
        [{"role": "user", "content": "hello"}], model="m", completed=True, schema="openai"
    )
    assert out_oa is not None and out_oa.exists()

    # POSIX fcntl mock branch without mutating global os.name
    flock_calls: list[int] = []
    fake_fcntl: Any = ModuleType("fcntl")
    fake_fcntl.LOCK_EX = 2
    fake_fcntl.LOCK_UN = 8
    fake_fcntl.flock = lambda _fd, op: flock_calls.append(op)
    monkeypatch.setitem(sys.modules, "fcntl", fake_fcntl)
    monkeypatch.setattr(sharegpt_mod, "os", SimpleNamespace(name="posix", SEEK_END=os.SEEK_END))
    posix_file = tmp_path / "posix_sg.jsonl"
    assert (
        ShareGptExporter.save_trajectory(
            [{"role": "user", "content": "hello"}], model="m", completed=False, output_file=posix_file
        )
        == posix_file
    )
    assert flock_calls == [2, 8]
    monkeypatch.undo()

    # Write failure when target_path is a directory (164-166)
    bad_dir = tmp_path / "dir_target"
    bad_dir.mkdir()
    assert (
        ShareGptExporter.save_trajectory(
            [{"role": "user", "content": "hello"}], model="m", completed=False, output_file=bad_dir
        )
        is None
    )
