# ==============================================================================
# File: tests/unit/application/agent/harness/test_turn_deliverables.py
# ==============================================================================

import json
from pathlib import Path
import pytest

from monika.application.agent.harness.turn_deliverables import (
    PresentDeliverablesInput,
    TurnDeliverablesTracker,
    handle_present_deliverables,
)
from monika.application.analysis.tools.unified_registry import unified_tool_registry


@pytest.mark.asyncio
async def test_present_deliverables_registered():
    tool = unified_tool_registry.get_tool("present_deliverables")
    assert tool is not None
    assert tool.category == "SYSTEM"


@pytest.mark.asyncio
async def test_deliverables_tracker_lifecycle(tmp_path: Path):
    tracker = TurnDeliverablesTracker(workspace_root=tmp_path)
    tracker.capture_turn_start()

    # Compute diff for synthetic target file
    hunks = tracker.compute_turn_diff(target_files=["src/test_module.py"])
    assert isinstance(hunks, list)


@pytest.mark.asyncio
async def test_handle_present_deliverables_execution():
    params = PresentDeliverablesInput(
        title="Refactor Risk Limits",
        summary="Updated max drawdown constraints and added property-based tests.",
        files_modified=["src/monika/domain/risk/risk_gate.py"],
        verification_evidence="== 5 passed in 0.12s ==",
        next_steps=["Deploy to paper trading", "Monitor slippage"],
    )

    raw_res = await handle_present_deliverables(params)
    data = json.loads(raw_res)

    assert data["status"] == "ok"
    assert "deliverables" in data
    d = data["deliverables"]
    assert d["title"] == "Refactor Risk Limits"
    assert d["verification_evidence"] == "== 5 passed in 0.12s =="
    assert len(d["next_steps"]) == 2


def test_split_batched_git_diff_multi_file_and_empty_diff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    import subprocess
    from monika.application.agent.harness.turn_deliverables import _split_batched_git_diff

    raw_multi = "\n".join(
        [
            "leading noise ignored",
            "diff --git a/a.py b/a.py",
            "--- a/a.py",
            "+++ b/a.py",
            "+x = 1",
            "diff --git a/b.py b/b.py",
            "--- a/b.py",
            "+++ b/b.py",
            "-y = 2",
        ]
    )
    split = _split_batched_git_diff(raw_multi, ["a.py", "b.py"])
    assert split["a.py"].startswith("diff --git a/a.py b/a.py") and "+x = 1" in split["a.py"]
    assert split["b.py"].startswith("diff --git a/b.py b/b.py") and "-y = 2" in split["b.py"]
    assert _split_batched_git_diff("", ["a.py"]) == {}

    tracker = TurnDeliverablesTracker(workspace_root=tmp_path)
    tracker._git_available = True

    def _fake_run(cmd: list[str], **_kw: object) -> SimpleNamespace:
        if cmd[:2] == ["git", "status"]:
            return SimpleNamespace(stdout=" M a.py\n M b.py\n")
        return SimpleNamespace(stdout=raw_multi)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    hunks = tracker.compute_turn_diff()
    by_path = {h.path: h for h in hunks}
    assert by_path["a.py"].insertions == 1 and by_path["b.py"].deletions == 1
