# ==============================================================================
# File: utils/worktree.py
# ==============================================================================

"""
Subagent Worktree Isolation Manager.
Provides isolated, dedicated git worktrees and temporary workspaces for subagents.
Prevents subagent file modifications, git operations, or concurrent tool runs
from colliding with or corrupting the main working tree.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.Utils.Worktree")

SUBAGENT_ID_REGEX = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_GIT_SAFE_CONFIG_FLAGS: tuple[str, ...] = (
    "-c",
    "filter.clean=",
    "-c",
    "filter.smudge=",
    "-c",
    "filter.process=",
    "-c",
    "core.fsmonitor=false",
)


def _git_cmd(*args: str) -> list[str]:
    """Build a git invocation bypassing slow smudge/clean filters and fsmonitor."""
    return ["git", *_GIT_SAFE_CONFIG_FLAGS, *args]


class SubagentWorktree:
    """
    Context manager for creating and automatically cleaning up an isolated
    git worktree or fallback isolated workspace for subagent execution.
    """

    def __init__(
        self,
        subagent_id: str | None = None,
        base_dir: Path | None = None,
        use_git: bool = True,
        auto_cleanup: bool = True,
        include_dirty_base: bool = False,
    ):
        if subagent_id is not None:
            if not SUBAGENT_ID_REGEX.match(subagent_id):
                raise ValueError(f"Invalid subagent_id: {subagent_id!r}. Must match regex {SUBAGENT_ID_REGEX.pattern}")
            self.subagent_id = subagent_id
        else:
            self.subagent_id = f"sub_{uuid.uuid4().hex[:8]}"

        self.base_dir = Path(base_dir or Path.cwd()).resolve()
        self.use_git = use_git
        self.auto_cleanup = auto_cleanup
        self.include_dirty_base = include_dirty_base

        worktree_root = (self.base_dir / ".worktrees").resolve()
        self.worktree_dir = (worktree_root / f"subagent-{self.subagent_id}").resolve()
        if not self.worktree_dir.is_relative_to(worktree_root):
            raise ValueError(f"Worktree directory {self.worktree_dir} is outside {worktree_root}")

        self.branch_name = f"subagent/{self.subagent_id}"
        self._is_git_worktree = False
        self._created = False
        self.parent_dirty_files: list[str] = []
        self.dirty_base_warning: str = ""
        self.dirty_sync_applied: bool = False

    def _is_in_git_repo(self) -> bool:
        """Check if base_dir is inside a valid git repository."""
        try:
            res = subprocess.run(
                _git_cmd("rev-parse", "--is-inside-work-tree"),
                cwd=str(self.base_dir),
                capture_output=True,
                text=True,
                timeout=30.0,
                check=False,
            )
            return res.returncode == 0 and "true" in res.stdout.strip().lower()
        except Exception:
            return False

    def _detect_parent_dirty_files(self) -> list[str]:
        """Inspect uncommitted tracked/untracked files in base_dir (ignoring .worktrees/)."""
        res = subprocess.run(
            _git_cmd("status", "--porcelain"),
            cwd=str(self.base_dir),
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return []
        dirty: list[str] = []
        for raw_line in res.stdout.splitlines():
            path_part = raw_line[3:].strip() if len(raw_line) > 3 else ""
            if " -> " in path_part:
                path_part = path_part.split(" -> ", 1)[1].strip()
            norm = path_part.replace("\\", "/")
            if not norm or norm.startswith(".worktrees/"):
                continue
            dirty.append(norm)
        return dirty

    def _sync_dirty_parent_state(self) -> bool:
        """Overlay uncommitted parent tracked diffs and untracked workspace files into worktree_dir."""
        applied_any = False
        diff_res = subprocess.run(
            _git_cmd("diff", "HEAD", "--binary"),
            cwd=str(self.base_dir),
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
        if diff_res.returncode == 0 and diff_res.stdout.strip():
            apply_res = subprocess.run(
                _git_cmd("apply", "--allow-empty", "-"),
                cwd=str(self.worktree_dir),
                input=diff_res.stdout,
                capture_output=True,
                text=True,
                timeout=30.0,
                check=False,
            )
            if apply_res.returncode == 0:
                applied_any = True
            else:
                logger.warning("[SubagentWorktree] Applying dirty parent diff failed: %s", apply_res.stderr.strip())

        untracked_res = subprocess.run(
            _git_cmd("ls-files", "--others", "--exclude-standard"),
            cwd=str(self.base_dir),
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
        if untracked_res.returncode == 0 and untracked_res.stdout.strip():
            for raw_rel in untracked_res.stdout.splitlines():
                rel = raw_rel.strip().replace("\\", "/")
                if not rel or rel.startswith(".worktrees/"):
                    continue
                src = (self.base_dir / rel).resolve()
                dst = (self.worktree_dir / rel).resolve()
                if (
                    not src.is_file()
                    or not src.is_relative_to(self.base_dir)
                    or not dst.is_relative_to(self.worktree_dir)
                ):
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                applied_any = True
        return applied_any

    def setup(self) -> Path:
        """Create the worktree directory and branch."""
        if self._created:
            return self.worktree_dir

        self.worktree_dir.parent.mkdir(parents=True, exist_ok=True)

        if self.use_git and self._is_in_git_repo():
            try:
                self.parent_dirty_files = self._detect_parent_dirty_files()
                if self.parent_dirty_files:
                    preview = ", ".join(self.parent_dirty_files[:5])
                    self.dirty_base_warning = (
                        f"Parent workspace has {len(self.parent_dirty_files)} uncommitted path(s) ({preview}); "
                        "worktree branches from committed HEAD unless include_dirty_base=True."
                    )
                    logger.warning("[SubagentWorktree] %s", self.dirty_base_warning)
                # Add git worktree on a dedicated branch
                cmd = _git_cmd("worktree", "add", "-b", self.branch_name, str(self.worktree_dir))
                proc = subprocess.run(
                    cmd,
                    cwd=str(self.base_dir),
                    capture_output=True,
                    text=True,
                    timeout=30.0,
                    check=False,
                )
                if proc.returncode == 0:
                    self._is_git_worktree = True
                    self._created = True
                    if self.include_dirty_base and self.parent_dirty_files:
                        self.dirty_sync_applied = self._sync_dirty_parent_state()
                    logger.info(
                        f"[SubagentWorktree] Created git worktree at {self.worktree_dir} (branch: {self.branch_name})"
                    )
                    return self.worktree_dir
                else:
                    logger.warning(
                        f"[SubagentWorktree] Git worktree add failed ({proc.stderr.strip()}), falling back to directory copy."
                    )
            except Exception as e:
                logger.warning(f"[SubagentWorktree] Failed creating git worktree: {e}, falling back.")

        # Fallback: create plain isolated scratch directory
        self.worktree_dir.mkdir(parents=True, exist_ok=True)
        self._is_git_worktree = False
        self._created = True
        logger.info(f"[SubagentWorktree] Created isolated scratch workspace at {self.worktree_dir}")
        return self.worktree_dir

    def get_diff(self) -> str:
        """Return git diff plus untracked/created file summary inside the worktree."""
        if not self.worktree_dir.exists():
            return ""
        chunks: list[str] = []
        if self._is_git_worktree:
            try:
                res = subprocess.run(
                    _git_cmd("diff", "HEAD"),
                    cwd=str(self.worktree_dir),
                    capture_output=True,
                    text=True,
                    timeout=30.0,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.strip():
                    chunks.append(res.stdout.strip())
                untracked = subprocess.run(
                    _git_cmd("ls-files", "--others", "--exclude-standard"),
                    cwd=str(self.worktree_dir),
                    capture_output=True,
                    text=True,
                    timeout=30.0,
                    check=False,
                )
                if untracked.returncode == 0 and untracked.stdout.strip():
                    files = [ln.strip() for ln in untracked.stdout.splitlines() if ln.strip()]
                    chunks.append("Untracked files created:\n" + "\n".join(f"- {f}" for f in files))
            except Exception:
                return "\n\n".join(chunks)
            return "\n\n".join(chunks)

        # Fallback scratch workspace: list created files relative to worktree_dir
        created: list[str] = []
        try:
            for p in sorted(self.worktree_dir.rglob("*")):
                if p.is_file():
                    created.append(p.relative_to(self.worktree_dir).as_posix())
        except Exception:
            return ""
        if created:
            return "Created files in isolated workspace:\n" + "\n".join(f"- {f}" for f in created)
        return ""

    def _collect_git_changed_files(self) -> Tuple[List[str], List[str]]:
        """Return `(all_changed_files, untracked_files)` relative paths inside the git worktree."""
        tracked: List[str] = []
        untracked: List[str] = []
        diff_names = subprocess.run(
            _git_cmd("diff", "--name-only", "HEAD"),
            cwd=str(self.worktree_dir),
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
        if diff_names.returncode == 0 and diff_names.stdout.strip():
            tracked = [ln.strip() for ln in diff_names.stdout.splitlines() if ln.strip()]

        untracked_proc = subprocess.run(
            _git_cmd("ls-files", "--others", "--exclude-standard"),
            cwd=str(self.worktree_dir),
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
        if untracked_proc.returncode == 0 and untracked_proc.stdout.strip():
            untracked = [ln.strip() for ln in untracked_proc.stdout.splitlines() if ln.strip()]

        combined = list(dict.fromkeys([*tracked, *untracked]))
        return combined, untracked

    def _run_targeted_checks(self, changed_files: List[str]) -> Tuple[bool, str]:
        """Run lightweight syntax and lint verification on modified Python files in the worktree."""
        py_files = [f for f in changed_files if f.endswith(".py") and (self.worktree_dir / f).is_file()]
        if not py_files:
            return True, ""

        compile_proc = subprocess.run(
            [sys.executable, "-m", "py_compile", *py_files],
            cwd=str(self.worktree_dir),
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
        if compile_proc.returncode != 0:
            msg = (compile_proc.stderr or compile_proc.stdout).strip()
            return False, f"py_compile failed: {msg}"

        ruff_proc = subprocess.run(
            [sys.executable, "-m", "ruff", "check", *py_files],
            cwd=str(self.worktree_dir),
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
        if ruff_proc.returncode != 0 and "No module named ruff" not in (ruff_proc.stderr or ""):
            msg = (ruff_proc.stdout or ruff_proc.stderr).strip()
            return False, f"ruff check failed: {msg}"

        return True, ""

    def _save_patch_file(self, patch_text: str, patch_dir: Optional[Path]) -> Path:
        target_dir = (patch_dir or (self.base_dir / "scratch" / "subagent_patches")).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        patch_path = target_dir / f"{self.subagent_id}.patch"
        patch_path.write_text(patch_text, encoding="utf-8")
        return patch_path

    def land_changes(
        self,
        *,
        apply: bool = True,
        require_clean_checks: bool = True,
        patch_dir: Optional[Path] = None,
        check_runner: Optional[Callable[[Path, List[str]], Tuple[bool, str]]] = None,
    ) -> Dict[str, Any]:
        """Land clean worktree edits onto `base_dir` or save a `.patch` artifact before cleanup."""
        if not self._created or not self.worktree_dir.exists():
            return {"status": "no_changes", "applied": False, "files": []}

        if self._is_git_worktree:
            changed_files, untracked_files = self._collect_git_changed_files()
            if not changed_files:
                return {"status": "no_changes", "applied": False, "files": []}

            if untracked_files:
                subprocess.run(
                    _git_cmd("add", "-N", "--", *untracked_files),
                    cwd=str(self.worktree_dir),
                    capture_output=True,
                    text=True,
                    timeout=30.0,
                    check=False,
                )

            diff_proc = subprocess.run(
                _git_cmd("diff", "HEAD", "--no-color"),
                cwd=str(self.worktree_dir),
                capture_output=True,
                text=True,
                timeout=30.0,
                check=False,
            )
            patch_text = diff_proc.stdout if diff_proc.returncode == 0 else ""
            if not patch_text.strip():
                return {"status": "no_changes", "applied": False, "files": changed_files}

            if not apply:
                saved = self._save_patch_file(patch_text, patch_dir)
                return {
                    "status": "patch_saved",
                    "applied": False,
                    "patch_path": str(saved),
                    "files": changed_files,
                }

            if require_clean_checks:
                checks_ok, check_out = (
                    check_runner(self.worktree_dir, changed_files)
                    if check_runner is not None
                    else self._run_targeted_checks(changed_files)
                )
                if not checks_ok:
                    saved = self._save_patch_file(patch_text, patch_dir)
                    return {
                        "status": "check_failed",
                        "applied": False,
                        "patch_path": str(saved),
                        "check_output": check_out,
                        "files": changed_files,
                    }

            dry = subprocess.run(
                _git_cmd("apply", "--check", "-"),
                cwd=str(self.base_dir),
                input=patch_text,
                capture_output=True,
                text=True,
                timeout=30.0,
                check=False,
            )
            if dry.returncode != 0:
                saved = self._save_patch_file(patch_text, patch_dir)
                return {
                    "status": "apply_conflict",
                    "applied": False,
                    "patch_path": str(saved),
                    "error": (dry.stderr or dry.stdout).strip(),
                    "files": changed_files,
                }

            applied = subprocess.run(
                _git_cmd("apply", "-"),
                cwd=str(self.base_dir),
                input=patch_text,
                capture_output=True,
                text=True,
                timeout=30.0,
                check=False,
            )
            if applied.returncode != 0:
                saved = self._save_patch_file(patch_text, patch_dir)
                return {
                    "status": "apply_conflict",
                    "applied": False,
                    "patch_path": str(saved),
                    "error": (applied.stderr or applied.stdout).strip(),
                    "files": changed_files,
                }

            logger.info(
                f"[SubagentWorktree] Applied {len(changed_files)} file(s) from {self.branch_name} onto {self.base_dir}"
            )
            return {"status": "applied", "applied": True, "files": changed_files}

        # Fallback non-git workspace: preserve files in scratch snapshot rather than deleting silently
        created = [
            p.relative_to(self.worktree_dir).as_posix() for p in sorted(self.worktree_dir.rglob("*")) if p.is_file()
        ]
        if not created:
            return {"status": "no_changes", "applied": False, "files": []}
        target_dir = (patch_dir or (self.base_dir / "scratch" / "subagent_patches")) / self.subagent_id
        target_dir.mkdir(parents=True, exist_ok=True)
        for rel in created:
            dest = target_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.worktree_dir / rel, dest)
        return {
            "status": "patch_saved",
            "applied": False,
            "patch_path": str(target_dir),
            "files": created,
        }

    def cleanup(self) -> None:
        """Prune and safely delete the worktree and temporary branch."""
        if not self._created or not self.worktree_dir.exists():
            return

        if self._is_git_worktree:
            try:
                # Remove git worktree
                subprocess.run(
                    _git_cmd("worktree", "remove", "--force", str(self.worktree_dir)),
                    cwd=str(self.base_dir),
                    capture_output=True,
                    text=True,
                    timeout=30.0,
                    check=False,
                )
                # Delete temporary branch
                subprocess.run(
                    _git_cmd("branch", "-D", self.branch_name),
                    cwd=str(self.base_dir),
                    capture_output=True,
                    text=True,
                    timeout=30.0,
                    check=False,
                )
                logger.info(f"[SubagentWorktree] Pruned git worktree and branch {self.branch_name}")
            except Exception as e:
                logger.warning(f"[SubagentWorktree] Error pruning git worktree: {e}")

        # Ensure directory is fully removed
        if self.worktree_dir.exists():
            try:
                shutil.rmtree(self.worktree_dir, ignore_errors=True)
            except Exception as e:
                logger.warning(f"[SubagentWorktree] Error deleting directory {self.worktree_dir}: {e}")

        self._created = False

    async def asetup(self) -> Path:
        """Non-blocking async wrapper for `setup()` via `asyncio.to_thread`."""
        return await asyncio.to_thread(self.setup)

    async def aget_diff(self) -> str:
        """Non-blocking async wrapper for `get_diff()` via `asyncio.to_thread`."""
        return await asyncio.to_thread(self.get_diff)

    async def aland_changes(
        self,
        *,
        apply: bool = True,
        require_clean_checks: bool = True,
        patch_dir: Optional[Path] = None,
        check_runner: Optional[Callable[[Path, List[str]], Tuple[bool, str]]] = None,
    ) -> Dict[str, Any]:
        """Non-blocking async wrapper for `land_changes()` via `asyncio.to_thread`."""
        return await asyncio.to_thread(
            self.land_changes,
            apply=apply,
            require_clean_checks=require_clean_checks,
            patch_dir=patch_dir,
            check_runner=check_runner,
        )

    async def acleanup(self) -> None:
        """Non-blocking async wrapper for `cleanup()` via `asyncio.to_thread`."""
        await asyncio.to_thread(self.cleanup)

    def __enter__(self) -> Path:
        return self.setup()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.auto_cleanup:
            self.cleanup()
