# ==============================================================================
# Package: monika.infrastructure.sandboxes
# File: worktree_manager.py
# ==============================================================================

"""
Git Worktree Isolation & Sandboxed Branch Management.
Enforces strict ref validation (`git rev-parse --verify --end-of-options`),
hook/fsmonitor/symlink suppression, sanitized child env, and AND-guarded teardown.
"""

from __future__ import annotations

import logging
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any

from monika.core.security.env_sanitizer import get_sanitized_environment

logger = logging.getLogger(__name__)


class WorktreeManager:
    """Manages isolated Git worktrees for agent task sandboxing."""

    def __init__(self, repo_path: str | Path | None = None):
        self.repo_path = Path(repo_path or Path.cwd()).resolve()

    def _run_git(self, args: list[str]) -> tuple[int, str, str]:
        """Run git command with sanitized env and hook/filter/symlink exploitation protections."""
        cmd = [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.symlinks=false",
            "-c",
            "filter.clean=",
            "-c",
            "filter.smudge=",
            "-c",
            "filter.process=",
        ] + args
        try:
            res = subprocess.run(
                cmd,
                cwd=str(self.repo_path),
                env=get_sanitized_environment(),
                capture_output=True,
                text=True,
                check=False,
                timeout=30.0,
            )
            return res.returncode, res.stdout.strip(), res.stderr.strip()
        except Exception as exc:
            return -1, "", str(exc)

    def is_git_repo(self) -> bool:
        code, out, _ = self._run_git(["rev-parse", "--is-inside-work-tree"])
        return code == 0 and out == "true"

    def _validate_ref(self, branch_or_commit: str) -> str:
        ref = (branch_or_commit or "").strip()
        if not ref or ref.startswith("-") or any(ch in ref for ch in ("\x00", "\n", "\r")):
            raise ValueError(f"Unsafe or invalid git ref: {branch_or_commit!r}")
        code, out, err = self._run_git(["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"])
        if code != 0 or not out:
            raise ValueError(f"Unresolvable git ref '{branch_or_commit}': {err or 'invalid revision'}")
        return ref

    def _is_in_sandbox_roots(self, target: Path) -> bool:
        temp_dir = Path(tempfile.gettempdir()).resolve()
        worktrees_dir = (self.repo_path / ".worktrees").resolve()
        return target.is_relative_to(temp_dir) or target.is_relative_to(worktrees_dir)

    def list_worktrees(self) -> list[dict[str, Any]]:
        """Lists active git worktrees."""
        code, out, _ = self._run_git(["worktree", "list", "--porcelain"])
        if code != 0:
            return []

        worktrees = []
        current: dict[str, Any] = {}
        for line in out.splitlines():
            line = line.strip()
            if not line:
                if current:
                    worktrees.append(current)
                    current = {}
                continue
            if line.startswith("worktree "):
                current["path"] = line[len("worktree ") :].strip()
            elif line.startswith("HEAD "):
                current["head"] = line[len("HEAD ") :].strip()
            elif line.startswith("branch "):
                current["branch"] = line[len("branch ") :].strip()
            elif line == "bare":
                current["bare"] = True
            elif line == "detached":
                current["detached"] = True

        if current:
            worktrees.append(current)
        return worktrees

    def create_worktree(
        self,
        branch_or_commit: str = "HEAD",
        worktree_path: str | Path | None = None,
        detach: bool = True,
    ) -> Path:
        """Create a new git worktree inside temp or `.worktrees/` using a verified commit ref."""
        if not self.is_git_repo():
            raise RuntimeError(f"Path '{self.repo_path}' is not a valid git repository.")

        validated_ref = self._validate_ref(branch_or_commit)

        if worktree_path is None:
            target_dir = Path(tempfile.mkdtemp(prefix="monika_worktree_"))
        else:
            target_dir = Path(worktree_path).resolve()
            if (
                target_dir == self.repo_path
                or target_dir.parent == target_dir
                or not self._is_in_sandbox_roots(target_dir)
            ):
                raise ValueError(
                    f"Invalid worktree path '{target_dir}': must reside under system temp or '<repo>/.worktrees'."
                )
            target_dir.parent.mkdir(parents=True, exist_ok=True)

        args = ["worktree", "add"]
        if detach:
            args.append("--detach")
        args.extend(["--", str(target_dir), validated_ref])

        code, out, err = self._run_git(args)
        if code != 0:
            if worktree_path is None and target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            raise RuntimeError(f"Failed to create git worktree: {err or out}")

        logger.info(f"[WorktreeManager] Created worktree at '{target_dir}' from '{validated_ref}'.")
        return target_dir

    def remove_worktree(self, worktree_path: str | Path, force: bool = True) -> bool:
        """Remove a registered sandboxed worktree using strict AND containment guards."""
        target = Path(worktree_path).resolve()
        if target == self.repo_path or target.parent == target:
            raise ValueError(f"Refusing to remove repository root or drive root: {target}")

        active_worktrees = self.list_worktrees()
        if active_worktrees and Path(active_worktrees[0].get("path", "")).resolve() == target:
            raise ValueError(f"Refusing to remove main worktree: {target}")

        is_known_worktree = any(Path(w.get("path", "")).resolve() == target for w in active_worktrees if w.get("path"))
        is_confined = self._is_in_sandbox_roots(target)

        if not (is_known_worktree and is_confined):
            raise ValueError(
                f"Refusing to remove worktree at '{target}': must be an active git worktree inside sandbox roots."
            )

        args = ["worktree", "remove"]
        if force:
            args.append("--force")
        args.extend(["--", str(target)])

        code, _, err = self._run_git(args)
        if code != 0:
            logger.warning(f"[WorktreeManager] Git worktree remove error: {err}. Attempting manual prune.")

        if target.exists() and is_known_worktree and is_confined:
            shutil.rmtree(target, ignore_errors=True)

        self.prune()
        return True

    def prune(self) -> None:
        """Prunes stale git worktree metadata."""
        self._run_git(["worktree", "prune"])
