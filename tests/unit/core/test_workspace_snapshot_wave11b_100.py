"""Wave 11B tests closing edge coverage gaps in core/primitives/workspace_snapshot.py."""

from __future__ import annotations

from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from monika.core.primitives.workspace_snapshot import WorkspaceSnapshot


def test_workspace_snapshot_failure_and_edge_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    snap_dir = tmp_path / "snap.git"
    mgr = WorkspaceSnapshot(workspace_root=ws, snapshot_dir=snap_dir)

    # 1. git init fails (111-112)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=1, stdout="", stderr="init boom"),
    )
    assert mgr.capture_snapshot("x") is None

    # 2. _stage_workspace fails on capture/diff/revert (129-130, 158, 196, 213)
    (snap_dir / "HEAD").parent.mkdir(parents=True, exist_ok=True)
    (snap_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    def _run_git_fail_add(cmd, *_a, **_k):
        if "cat-file" in cmd:
            return SimpleNamespace(returncode=0, stdout="commit\n", stderr="")
        if "add" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="add fail")
        if "write-tree" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="tree fail")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _run_git_fail_add)
    assert mgr.capture_snapshot("x") is None
    assert mgr.diff_since("deadbeef") == ""
    assert mgr.revert_to("deadbeef") is False

    # 3. write-tree fails (161) and commit-tree fails (173)
    def _run_git_fail_tree(cmd, *_a, **_k):
        if "write-tree" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="tree fail")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _run_git_fail_tree)
    assert mgr.capture_snapshot("x") is None

    def _run_git_fail_commit(cmd, *_a, **_k):
        if "write-tree" in cmd:
            return SimpleNamespace(returncode=0, stdout="abc\n", stderr="")
        if "commit-tree" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="commit fail")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _run_git_fail_commit)
    assert mgr.capture_snapshot("x") is None

    # 4. _prune_empty_parents handles OSError (148-149)
    nested = ws / "a" / "b"
    nested.mkdir(parents=True)
    orig_iterdir = Path.iterdir

    def _boom_iterdir(self: Path):
        if self == nested:
            raise OSError("perm denied")
        return orig_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _boom_iterdir)
    mgr._prune_empty_parents(nested)

    # 5. revert_to skips blank added line (219) and fails on checkout error (241-242)
    tracked = ws / "keep.txt"
    tracked.write_text("v1", encoding="utf-8")

    def _run_git_fail_co(cmd, *_a, **_k):
        if "cat-file" in cmd:
            return SimpleNamespace(returncode=0, stdout="commit\n", stderr="")
        if "diff" in cmd and "--diff-filter=A" in cmd:
            return SimpleNamespace(returncode=0, stdout="\n   \n", stderr="")
        if "ls-tree" in cmd:
            return SimpleNamespace(returncode=0, stdout="keep.txt\n", stderr="")
        if "checkout" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="co fail")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _run_git_fail_co)
    assert mgr.revert_to("deadbeef") is False
