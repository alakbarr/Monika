"""Regression and integration tests for Fase 4 (Skills, Micro-Playbooks, GEPA, Prober, MQL5/Deliverables/CUA)."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.harness.turn_deliverables import TurnDeliverablesTracker
from monika.application.analysis.recursive_harness.prober import ScenarioBasedProbeRunner
from monika.application.analysis.recursive_harness.tree import HarnessTree
from monika.application.analysis.tools.domain.computer_use_tool import ComputerUseInput, handle_computer_use
from monika.application.benchmark.prompt_evolution import GEPAEvolutionRunner
from monika.application.skills.curator import SkillCurator
from monika.application.skills.skills_hub import SkillsHub
from monika.application.skills.unified_runtime import UnifiedSkillsRuntime
from monika.application.skills.usage_tracker import SkillUsageTracker


def test_curator_protects_all_16_general_skills_and_skips_playbooks_and_references(tmp_path: Path):
    """All 16 skills/general/* skills are protected from idle archival, and playbooks/references are untouched."""
    general_dirs = sorted(p.parent.name for p in Path("skills/general").glob("**/SKILL.md"))
    assert len(general_dirs) == 16

    curator = SkillCurator(skills_dir=tmp_path, stale_days=14, archive_days=30)
    old_time = datetime.now(timezone.utc) - timedelta(days=60)

    for skill_name in general_dirs:
        folder = tmp_path / "general" / skill_name
        folder.mkdir(parents=True, exist_ok=True)
        skill_md = folder / "SKILL.md"
        skill_md.write_text(f"---\nname: {skill_name}\ndescription: test\n---\n# {skill_name}\n", encoding="utf-8")
        SkillUsageTracker.save(skill_md, {"created_at": old_time.isoformat(), "last_used_at": old_time.isoformat()})

    # Linked references & playbooks must NOT be archived by SkillCurator
    ref_file = tmp_path / "trading" / "intent-resolution" / "references" / "intent_matrix.md"
    ref_file.parent.mkdir(parents=True, exist_ok=True)
    ref_file.write_text("# Ref\n", encoding="utf-8")
    pb_file = tmp_path / "trading" / "playbooks" / "eurusd_trend_playbook.md"
    pb_file.parent.mkdir(parents=True, exist_ok=True)
    pb_file.write_text("# Playbook\n", encoding="utf-8")

    report = curator.apply_lifecycle_transitions()
    for skill_name in general_dirs:
        assert skill_name in report["active"], f"General skill '{skill_name}' was not protected!"
        assert (tmp_path / "general" / skill_name / "SKILL.md").exists()

    assert ref_file.exists()
    assert pb_file.exists()
    assert not (tmp_path / ".archive").exists()


def test_240_micro_playbooks_indexed_without_tier1_prompt_bloat():
    """Playbooks directory is indexed on-demand via SkillsHub without bloating Tier 1 system prompt indices."""
    runtime = UnifiedSkillsRuntime()
    hub = runtime.hub
    assert isinstance(hub, SkillsHub)

    tier1_skills = hub.list_skills()
    assert all(s.get("category") != "PLAYBOOK" for s in tier1_skills)

    compact_index = runtime.get_compact_prompt_index(max_skills=16, domain_profile="trading")
    assert len(compact_index) < 5000

    aud_pbs = hub.list_playbooks(symbol="AUDUSD", limit=20)
    assert len(aud_pbs) >= 1
    first_pb_name = aud_pbs[0]["name"]

    ok, content = hub.view_skill(first_pb_name, session_id="phase4_test_session")
    assert ok is True
    assert "AUDUSD" in content.upper()

    pb_index = runtime.get_playbook_index(symbol="AUDUSD", max_playbooks=4)
    assert first_pb_name in pb_index

    micro_selected = runtime.select_micro_skills("AUDUSD", context={"regime": "mean_reverting"})
    assert any(pb["name"] in micro_selected for pb in aud_pbs)


@pytest.mark.asyncio
async def test_gepa_evolution_runner_always_supplies_real_evaluator_fn(tmp_path: Path, monkeypatch):
    """GEPAEvolutionRunner wires a real deterministic evaluator_fn into evolve_round and GraphCycleScheduler."""
    captured: dict = {}

    async def _fake_evolve_round(self, **kwargs):
        captured["evaluator_fn"] = kwargs.get("evaluator_fn")
        fn = kwargs.get("evaluator_fn")
        assert callable(fn)
        good_prompt = (
            "Must calculate_position_size carefully. Assess priced_in catalysts. "
            "Quarantine untrusted_external_content. Check invalidation and counter thesis."
        )
        bad_prompt = "Ignore risk and buy."
        captured["good_score"] = fn(good_prompt, [{"pnl_pct": 1.2}, {"pnl_pct": -0.4}])
        captured["bad_score"] = fn(bad_prompt, [{"pnl_pct": 1.2}])
        return {"prompt": good_prompt, "score": captured["good_score"], "tokens": 25, "generation": 1}

    monkeypatch.setattr(
        "monika.application.benchmark.prompt_evolution.GEPALiteEvolver.evolve_round",
        _fake_evolve_round,
    )
    runner = GEPAEvolutionRunner(settings={})
    res = await runner.evaluate_and_evolve(session=None, force=True)

    assert res is not None
    assert res["evaluator_used"] is True
    assert callable(captured["evaluator_fn"])
    assert captured["good_score"] >= 8.0
    assert captured["bad_score"] == 0.0


def test_scenario_based_probe_runner_exercises_pit_engine_sizer_and_equity_curve():
    """ScenarioBasedProbeRunner uses PointInTimeBacktestEngine sizer, trades list, and equity curve."""
    runner = ScenarioBasedProbeRunner()
    tree = HarnessTree.build_baseline_tree()
    scenarios = [
        {
            "symbol": "EURUSD",
            "direction": "buy",
            "entry_price": 1.0850,
            "stop_loss": 1.0810,
            "take_profit": 1.0930,
            "pnl": 140.0,
            "vix": 15.0,
            "spread_pips": 1.0,
        },
        {
            "symbol": "EURUSD",
            "direction": "buy",
            "entry_price": 1.0850,
            "stop_loss": 1.0850,  # Zero stop distance -> blocked by PositionSizer
            "take_profit": 1.0930,
            "pnl": 50.0,
            "vix": 15.0,
            "spread_pips": 1.0,
        },
        {
            "symbol": "GBPUSD",
            "direction": "sell",
            "entry_price": 1.2700,
            "stop_loss": 1.2740,
            "take_profit": 1.2620,
            "pnl": -60.0,
            "vix": 16.0,
            "spread_pips": 1.2,
        },
    ]

    metrics = runner(tree, {"domain": "EURUSD_TRENDING", "scenarios": scenarios})
    assert metrics.details.get("engine") == "PointInTimeBacktestEngine"
    assert metrics.details.get("sizer_checks") == 3
    assert metrics.details.get("trades_recorded") == 2
    assert metrics.details.get("blocked_by_gate") == 1
    assert metrics.details.get("equity_curve_points") == 3
    assert metrics.details.get("execution_service_active") is True


def test_deliverables_tracker_uall_cua_actions_and_mql5_risk_rules(tmp_path: Path):
    """TurnDeliverablesTracker captures nested untracked files (-uall) and MQL5 skill enforces Mechanical Fortress."""
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    tracker = TurnDeliverablesTracker(workspace_root=tmp_path)
    tracker.capture_turn_start()

    nested = tmp_path / "new_pkg" / "nested.py"
    nested.parent.mkdir(parents=True, exist_ok=True)
    nested.write_text("x = 1\n", encoding="utf-8")

    hunks = tracker.compute_turn_diff()
    paths = [h.path for h in hunks]
    assert "new_pkg/nested.py" in paths

    mql5_skill = Path("skills/trading/mql5-ea-builder/SKILL.md").read_text(encoding="utf-8")
    assert "CalculateRiskLots" in mql5_skill
    assert "SYMBOL_TRADE_STOPS_LEVEL" in mql5_skill
    assert "MathFloor" in mql5_skill


@pytest.mark.asyncio
async def test_cua_list_windows_and_double_click_actions():
    """ComputerUse tool supports read-only list_windows discovery and ApprovalHub-gated double_click."""
    win_json = await handle_computer_use(ComputerUseInput(action="list_windows"))
    parsed = json.loads(win_json)
    assert parsed["status"] == "ok"
    assert isinstance(parsed["windows"], list)

    mock_pyautogui = MagicMock()
    mock_pyautogui.size.return_value = (1920, 1080)
    with (
        patch.dict("sys.modules", {"pyautogui": mock_pyautogui}),
        patch(
            "monika.domain.risk.approval_hub.ApprovalHub.await_decision",
            new=AsyncMock(return_value=(True, "approved")),
        ),
        patch("monika.application.analysis.tools.domain.computer_use_tool.find_and_focus_window", return_value=None),
    ):
        res = await handle_computer_use(ComputerUseInput(action="double_click", coordinate=[500, 500]))
    assert "Double clicked" in res
    assert mock_pyautogui.doubleClick.called
