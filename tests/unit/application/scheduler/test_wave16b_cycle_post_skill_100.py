"""Wave 16B tests closing exact residual gaps in cycle_scheduler, edge_strategy_runner, post_release_analyzer, and unified_runtime."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.scheduler import cycle_scheduler as cs_mod
from monika.application.scheduler import edge_strategy_runner as esr_mod
from monika.application.scheduler import post_release_analyzer as pra_mod
from monika.application.skills import unified_runtime as ur_mod


@pytest.mark.asyncio
async def test_cycle_scheduler_timesfm_default_profiles_skips_non_dict_and_passes_ctx_len(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers cycle_scheduler.py: 366->368 (non-list profiles fallback),
    # 379 (non-dict profile skipped), 396 (context_length passed)
    seen_calls: list[dict[str, object]] = []

    from monika.application.analytics import paper_tracker as pt_mod
    from monika.core.config import risk_defaults as rd_mod
    from monika.core.container import ServiceContainer
    from monika.domain.ports.llm_runtime_port import LlmRuntimePort
    from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort
    from unittest.mock import MagicMock

    class _Tx:
        async def __aenter__(self) -> object:
            return SimpleNamespace()

        async def __aexit__(self, *_a: object) -> None:
            return None

    monkeypatch.setattr(cs_mod, "get_session", lambda: _Tx())
    monkeypatch.setattr(
        pt_mod.PaperTracker,
        "get_statistics",
        AsyncMock(return_value={"total_trades": 5, "win_rate_pct": 60.0}),
    )
    fake_cs = MagicMock(spec=SchedulerCycleStorePort)
    fake_cs.is_budget_paused = AsyncMock(return_value=False)
    fake_cs.get_rolling_7day_cost = AsyncMock(return_value={"projected_monthly": 0.0})
    fake_cs.get_system_config_row = AsyncMock(return_value=None)
    fake_cs.list_open_positions = AsyncMock(return_value=[])
    fake_cs.commit_tx = AsyncMock()
    fake_llm = MagicMock(spec=LlmRuntimePort)
    fake_llm.run_timesfm_universe_forecasts = AsyncMock(side_effect=lambda **kw: seen_calls.append(kw))

    container = ServiceContainer.get_instance()
    had_c = container.has("scheduler_cycle_store")
    prev_c = container.get("scheduler_cycle_store") if had_c else None
    had_l = container.has("llm_runtime_port")
    prev_l = container.get("llm_runtime_port") if had_l else None
    container.register_instance("scheduler_cycle_store", fake_cs)
    container.register_instance("llm_runtime_port", fake_llm)
    try:
        sched = cs_mod.CycleScheduler.__new__(cs_mod.CycleScheduler)
        sched.settings = {"trading": {"auto_execute": False}}
        sched.asset_universe = ["EURUSD"]
        sched.dry_run = True
        sched._mt5 = None
        # 1) non-list profiles -> default fallback (366->368)
        monkeypatch.setattr(rd_mod, "get_timesfm_config", lambda _s: {"schedule_profiles": None})
        await sched._pre_cycle_setup(forced=True)
        # 2) non-dict item skipped (379) + valid context_length passed (396)
        monkeypatch.setattr(
            rd_mod,
            "get_timesfm_config",
            lambda _s: {
                "schedule_profiles": [
                    "bad-entry",
                    {"timeframe": "H1", "horizon_steps": 12, "cache_ttl_hours": 1.0, "context_length": 64},
                ]
            },
        )
        await sched._pre_cycle_setup(forced=True)
    finally:
        if had_c and prev_c is not None:
            container.register_instance("scheduler_cycle_store", prev_c)
        if had_l and prev_l is not None:
            container.register_instance("llm_runtime_port", prev_l)
    assert any(c.get("context_length") == 64 for c in seen_calls)


@pytest.mark.asyncio
async def test_edge_strategy_runner_loop_exit_and_quant_universe_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers edge_strategy_runner.py: 103->exit, 108->103, 113->exit, 283->282, 292->282
    from monika.application.orchestrator import startup_choreography as sc_mod

    class _Tx:
        async def __aenter__(self) -> object:
            return SimpleNamespace()

        async def __aexit__(self, *_a: object) -> None:
            return None

    monkeypatch.setattr(esr_mod, "get_session", lambda: _Tx())
    monkeypatch.setattr(sc_mod, "wait_cancellable_event", AsyncMock(return_value=True))
    calls = {"sleep": 0}

    async def _sleep(*_a: object, **_k: object) -> bool:
        calls["sleep"] += 1
        if calls["sleep"] == 1:
            runner._running = False
            return True
        return False

    monkeypatch.setattr(sc_mod, "wait_cancellable_sleep", _sleep)
    runner = esr_mod.EdgeStrategyRunner.__new__(esr_mod.EdgeStrategyRunner)
    runner.settings = {}
    runner._running = True
    runner._stop_event = asyncio.Event()
    runner.recovery_event = asyncio.Event()
    runner.recovery_event.set()
    runner.poll_seconds = 1
    runner.reload_strategies_from_db = AsyncMock()
    runner.run_once = AsyncMock()
    await runner.start()
    assert runner.run_once.await_count == 1

    # Also test stop() without _stop_event (113->exit) and start() with _running=False (103->exit)
    del runner._stop_event
    runner.stop()
    assert runner._running is False
    runner._stop_event = asyncio.Event()
    runner._running = False
    await runner.start()

    # 283->282 (missing file skipped) & 292->282 (empty loaded list skipped)
    empty_json = tmp_path / "empty_u.json"
    empty_json.write_text('{"symbols": []}', encoding="utf-8")
    assert runner._resolve_quant_universe_list({"quant_universe_file": str(empty_json)}) == []
    assert runner._resolve_quant_universe_list({"quant_universe_file": str(tmp_path / "missing.json")}) == []


@pytest.mark.asyncio
async def test_post_release_analyzer_non_cb_and_non_tier1_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers post_release_analyzer.py: 313->312 (cat not CB), 316->312 (currency not in cb_map),
    # 459-460 (dec_cli classifies non-tier1 event -> is_tier1 stays False)
    from monika.core.primitives import _decision_calendar as dc_mod
    from monika.domain.ports import runtime_ports as rp_mod

    monkeypatch.setattr(rp_mod, "resolve_native_decision_client", lambda **_k: SimpleNamespace())
    monkeypatch.setattr(
        dc_mod,
        "classify_calendar_events_batch_with_decision_model",
        AsyncMock(return_value={0: "OTHER", 1: "CB_RATE_DECISION"}),
    )
    analyzer = pra_mod.PostReleaseAnalyzer.__new__(pra_mod.PostReleaseAnalyzer)
    analyzer.settings = {}
    analyzer._fundamental = SimpleNamespace()
    ev0 = SimpleNamespace(
        currency="USD",
        event_name="Misc",
        impact="LOW",
        actual="1",
        forecast="1",
        release_time=datetime(2026, 8, 10, tzinfo=timezone.utc),
    )
    ev1 = SimpleNamespace(
        currency="ZZZ",
        event_name="Odd CB",
        impact="LOW",
        actual="1",
        forecast="1",
        release_time=datetime(2026, 8, 10, tzinfo=timezone.utc),
    )
    out = await analyzer._fetch_cb_redline_summary([ev0, ev1])
    assert out is None

    # 459-460: _do_targeted_reanalysis with non-tier1 event and decision client classifying non-tier1
    analyzer._per_asset = SimpleNamespace()
    analyzer._fundamental = None
    await analyzer._do_targeted_reanalysis(["EURUSD"], "ctx", [ev0])


@pytest.mark.asyncio
async def test_unified_runtime_select_skills_scoring_edge_branches() -> None:
    # Covers unified_runtime.py: 522->521 (prob_map key not in criteria or non-numeric),
    # 526->528 (prob below min_prob and idx>0), 533 (top_choice in criteria not ranked), 536->535 (det_match already ranked)
    rt = ur_mod.UnifiedSkillsRuntime.__new__(ur_mod.UnifiedSkillsRuntime)

    class _DecClient:
        supports_native_decisions = True

        async def classify_json(self, **_kw: object) -> dict[str, object]:
            return {
                "best_skill": "skill_b",
                "_probabilities": {
                    "best_skill": {
                        "unknown_skill": 0.99,
                        "skill_a": "bad",
                        "skill_c": 0.1,
                        "skill_d": 0.05,
                    }
                },
            }

    rt.match_skills_for_prompt = lambda *_a, **_k: ["skill_b", "skill_c"]
    rt.get_skill_catalog = lambda **_k: [
        {"name": "skill_a", "description": "a"},
        {"name": "skill_b", "description": "b"},
        {"name": "skill_c", "description": "c"},
        {"name": "skill_d", "description": "d"},
    ]
    out = await rt.amatch_skills_for_prompt("test query", decision_client=_DecClient(), top_k=3, min_prob=0.5)
    assert out[0] == "skill_b" and "skill_c" in out
