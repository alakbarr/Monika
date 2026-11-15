"""Phase 2A tests: delegate_tool workspace-bound executor, 4-block prompt, and worktree landing."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest

from monika.application.analysis.subagent_spawner import SubagentResult, SubagentSpec
from monika.application.analysis.tools.domain.delegate_tool import (
    DelegateTaskInput,
    _WorkspaceBoundExecutor,
    handle_delegate_task,
)
from monika.application.analysis.tools.session_scope import get_active_workspace_cwd
from monika.core.primitives.worktree import SubagentWorktree


def _init_git_repo(repo_dir: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(repo_dir), check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "config", "user.email", "test@monika.local"],
        cwd=str(repo_dir),
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Monika Test"],
        cwd=str(repo_dir),
        check=True,
        capture_output=True,
        text=True,
    )
    (repo_dir / "app.py").write_text("def greet() -> str:\n    return 'hello'\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo_dir), check=True, capture_output=True, text=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo_dir), check=True, capture_output=True, text=True)


@pytest.mark.asyncio
async def test_delegate_binds_injected_executor_to_worktree_and_compiles_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed_cwds: List[str] = []
    observed_args: List[Dict[str, Any]] = []

    class _InjectedExec:
        def get_tool_schema(self, tool_name: str) -> Dict[str, Any]:
            return {"type": "function", "function": {"name": tool_name, "parameters": {"type": "object"}}}

        async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> str:
            observed_cwds.append(get_active_workspace_cwd() or "")
            observed_args.append(dict(arguments))
            return "ok"

    class _TmpWorktree:
        def __init__(self, subagent_id: str | None = None, use_git: bool = True, **kwargs: Any) -> None:
            self.subagent_id = subagent_id or "wt_test"
            self.worktree_dir = tmp_path / "wt"

        def setup(self) -> Path:
            self.worktree_dir.mkdir(parents=True, exist_ok=True)
            return self.worktree_dir

        def get_diff(self) -> str:
            return ""

        def cleanup(self) -> None:
            return None

    captured_specs: List[SubagentSpec] = []

    class _FakeWorker:
        def __init__(self, spec: SubagentSpec) -> None:
            self.spec = spec
            captured_specs.append(spec)

        async def run(self) -> SubagentResult:
            assert isinstance(self.spec.tool_executor, _WorkspaceBoundExecutor)
            await self.spec.tool_executor.execute("terminal", {"command": "pytest -q"})
            blocked = await self.spec.tool_executor.execute("place_order", {"symbol": "EURUSD"})
            assert "BLOCKED" in blocked
            return SubagentResult(worker_id=self.spec.worker_id, role=self.spec.role, success=True, content="done")

    monkeypatch.setattr("monika.application.analysis.tools.domain.delegate_tool.SubagentWorktree", _TmpWorktree)
    monkeypatch.setattr("monika.application.analysis.tools.domain.delegate_tool.SubagentWorker", _FakeWorker)

    assert get_active_workspace_cwd() is None
    res = await handle_delegate_task(
        DelegateTaskInput(task="Implement helper", role="python_developer", isolated_worktree=True),
        context={"tool_executor": _InjectedExec()},
    )
    assert "Status: Success" in res
    assert get_active_workspace_cwd() is None
    assert observed_cwds == [str(tmp_path / "wt")]
    assert observed_args[0]["cwd"] == str(tmp_path / "wt")

    spec = captured_specs[0]
    assert "=== ROLE DIRECTIVE ===" in spec.system_prompt
    assert "CONSTITUTION (FROZEN ZONE A)" in spec.system_prompt
    assert "ACTIVE_TASK_ROLE: coding_agent" in spec.system_prompt


def test_subagent_worktree_land_changes_applies_or_saves_patch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    # 1. Clean edit + passing check -> applied to base_dir before cleanup
    wt1 = SubagentWorktree(subagent_id="wt_apply_ok", base_dir=repo, use_git=True)
    wt1_dir = wt1.setup()
    (wt1_dir / "app.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    (wt1_dir / "helper.py").write_text("VALUE = 42\n", encoding="utf-8")

    landing_ok = wt1.land_changes(apply=True)
    assert landing_ok["applied"] is True
    assert landing_ok["status"] == "applied"
    wt1.cleanup()
    assert "return 'hi'" in (repo / "app.py").read_text(encoding="utf-8")
    assert (repo / "helper.py").read_text(encoding="utf-8").strip() == "VALUE = 42"

    # 2. Check failure (syntax error) -> NOT applied, patch saved
    wt2 = SubagentWorktree(subagent_id="wt_check_fail", base_dir=repo, use_git=True)
    wt2_dir = wt2.setup()
    (wt2_dir / "app.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
    landing_fail = wt2.land_changes(apply=True, patch_dir=tmp_path / "patches")
    assert landing_fail["applied"] is False
    assert landing_fail["status"] == "check_failed"
    patch_file = Path(landing_fail["patch_path"])
    assert patch_file.exists()
    assert "def broken" in patch_file.read_text(encoding="utf-8")
    wt2.cleanup()
    # Base repo remained intact
    assert "return 'hi'" in (repo / "app.py").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_delegate_preserves_patch_when_subagent_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    def _worktree_factory(subagent_id: str | None = None, use_git: bool = True) -> SubagentWorktree:
        return SubagentWorktree(subagent_id=subagent_id, base_dir=repo, use_git=use_git)

    class _FailingWorker:
        def __init__(self, spec: SubagentSpec) -> None:
            self.spec = spec

        async def run(self) -> SubagentResult:
            wt = Path((self.spec.metadata or {})["workspace_cwd"])
            (wt / "app.py").write_text("def greet() -> str:\n    return 'partial'\n", encoding="utf-8")
            return SubagentResult(
                worker_id=self.spec.worker_id,
                role=self.spec.role,
                success=False,
                content="Timed out after edits.",
            )

    monkeypatch.setattr("monika.application.analysis.tools.domain.delegate_tool.SubagentWorktree", _worktree_factory)
    monkeypatch.setattr("monika.application.analysis.tools.domain.delegate_tool.SubagentWorker", _FailingWorker)

    out = await handle_delegate_task(
        DelegateTaskInput(task="Refactor greet", role="python_developer", isolated_worktree=True)
    )
    assert "Status: Failed" in out
    assert "Worktree Landing: patch_saved" in out
    assert ".patch" in out
    # Partial edits were NOT merged automatically onto base_dir, but patch was preserved
    assert "return 'hello'" in (repo / "app.py").read_text(encoding="utf-8")
    patches = list((repo / "scratch" / "subagent_patches").glob("*.patch"))
    assert len(patches) == 1
    assert "return 'partial'" in patches[0].read_text(encoding="utf-8")
