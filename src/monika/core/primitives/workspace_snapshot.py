"""Bare shadow-Git workspace snapshotting independent of repository .git history."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess

from monika.core.paths import get_data_dir

logger = logging.getLogger("Monika.Core.Primitives.WorkspaceSnapshot")

_DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".git/",
    ".git/**",
    ".worktrees/",
    "venv/",
    ".venv/",
    "node_modules/",
    "target/",
    "data/",
    "*.apk",
    "__pycache__/",
    "*.pyc",
    ".coverage*",
)


@dataclass(frozen=True)
class SnapshotMetadata:
    """Immutable record for a captured shadow workspace snapshot."""

    snapshot_id: str
    label: str
    created_at: str


class WorkspaceSnapshot:
    """Tracks, diffs, and reverts workspace state via an isolated bare shadow-Git store."""

    def __init__(
        self,
        workspace_root: Path | str,
        *,
        snapshot_dir: Path | str | None = None,
        git_executable: str | None = None,
        command_timeout_s: float = 30.0,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.command_timeout_s = max(1.0, float(command_timeout_s))
        self._git_exe = git_executable if git_executable is not None else (shutil.which("git") or "")
        if snapshot_dir is not None:
            self.snapshot_git_dir = Path(snapshot_dir).resolve()
        else:
            ws_hash = hashlib.sha256(str(self.workspace_root).encode("utf-8")).hexdigest()[:16]
            self.snapshot_git_dir = (get_data_dir() / "snapshots" / f"{ws_hash}.git").resolve()

    def _git_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["GIT_DIR"] = str(self.snapshot_git_dir)
        env["GIT_WORK_TREE"] = str(self.workspace_root)
        env["GIT_TERMINAL_PROMPT"] = "0"
        # Disable workspace git filters and fsmonitor via env so _run_git argv[0] stays clean.
        env["GIT_CONFIG_COUNT"] = "4"
        env["GIT_CONFIG_KEY_0"] = "filter.clean"
        env["GIT_CONFIG_VALUE_0"] = ""
        env["GIT_CONFIG_KEY_1"] = "filter.smudge"
        env["GIT_CONFIG_VALUE_1"] = ""
        env["GIT_CONFIG_KEY_2"] = "filter.process"
        env["GIT_CONFIG_VALUE_2"] = ""
        env["GIT_CONFIG_KEY_3"] = "core.fsmonitor"
        env["GIT_CONFIG_VALUE_3"] = "false"
        return env

    def _run_git(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self._git_exe, *args],
            cwd=str(cwd or self.workspace_root),
            env=self._git_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.command_timeout_s,
            check=False,
        )

    def _ensure_initialized(self) -> bool:
        if not self._git_exe or not self.workspace_root.is_dir():
            return False
        head_file = self.snapshot_git_dir / "HEAD"
        if not head_file.exists():
            self.snapshot_git_dir.mkdir(parents=True, exist_ok=True)
            init_res = subprocess.run(
                [self._git_exe, "init", "--bare", str(self.snapshot_git_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.command_timeout_s,
                check=False,
            )
            if init_res.returncode != 0:
                logger.warning("Shadow git init failed: %s", init_res.stderr.strip())
                return False
            self._run_git("config", "core.autocrlf", "false")
            self._run_git("config", "core.quotepath", "false")
            self._run_git("config", "user.name", "Monika Snapshot")
            self._run_git("config", "user.email", "snapshot@monika.local")
        exclude_patterns = list(_DEFAULT_EXCLUDES)
        if self.snapshot_git_dir != self.workspace_root and self.snapshot_git_dir.is_relative_to(self.workspace_root):
            rel_snap = self.snapshot_git_dir.relative_to(self.workspace_root).as_posix().strip("/")
            exclude_patterns.extend([f"/{rel_snap}/", f"/{rel_snap}/**"])
        exclude_file = self.snapshot_git_dir / "info" / "exclude"
        exclude_file.parent.mkdir(parents=True, exist_ok=True)
        exclude_file.write_text("\n".join(exclude_patterns) + "\n", encoding="utf-8")
        return True

    def _stage_workspace(self) -> bool:
        res = self._run_git("add", "-A", "--", ".")
        if res.returncode != 0:
            logger.debug("Shadow git add failed: %s", res.stderr.strip())
            return False
        return True

    def _is_valid_commit(self, snapshot_id: str) -> bool:
        clean_id = snapshot_id.strip()
        if not clean_id or not self.snapshot_git_dir.exists() or not self._git_exe:
            return False
        res = self._run_git("cat-file", "-t", clean_id)
        return res.returncode == 0 and res.stdout.strip() == "commit"

    def _prune_empty_parents(self, directory: Path) -> None:
        current = directory
        while current != self.workspace_root and current.is_relative_to(self.workspace_root):
            try:
                if current.exists() and not any(current.iterdir()):
                    current.rmdir()
                else:
                    break
            except OSError:
                break
            current = current.parent

    def capture_snapshot(self, label: str = "") -> str | None:
        """Capture current workspace files into an isolated shadow commit."""
        try:
            if not self._ensure_initialized():
                return None
            if not self._stage_workspace():
                return None
            tree_res = self._run_git("write-tree")
            if tree_res.returncode != 0:
                return None
            tree_sha = tree_res.stdout.strip()

            parent_res = self._run_git("rev-parse", "--verify", "-q", "refs/heads/snapshots")
            commit_args = ["commit-tree", tree_sha]
            if parent_res.returncode == 0 and parent_res.stdout.strip():
                commit_args.extend(["-p", parent_res.stdout.strip()])
            message = label.strip() or "workspace snapshot"
            commit_args.extend(["-m", message])

            commit_res = self._run_git(*commit_args)
            if commit_res.returncode != 0:
                return None
            commit_sha = commit_res.stdout.strip()
            self._run_git("update-ref", "refs/heads/snapshots", commit_sha)

            log_path = self.snapshot_git_dir / "snapshot_log.jsonl"
            entry = {
                "snapshot_id": commit_sha,
                "label": message,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
            return commit_sha
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Failed to capture shadow snapshot: %s", exc)
            return None

    def diff_since(self, snapshot_id: str, *, max_chars: int = 4000) -> str:
        """Return a bounded file-status and stat diff from snapshot_id to live workspace."""
        try:
            if not self._is_valid_commit(snapshot_id) or not self.workspace_root.is_dir():
                return ""
            if not self._stage_workspace():
                return ""
            status_res = self._run_git("diff", "--name-status", snapshot_id.strip())
            stat_res = self._run_git("diff", "--stat", snapshot_id.strip())
            parts = [p.strip() for p in (status_res.stdout, stat_res.stdout) if p.strip()]
            combined = "\n\n".join(parts)
            return combined[:max_chars]
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Failed to compute shadow diff: %s", exc)
            return ""

    def revert_to(self, snapshot_id: str) -> bool:
        """Restore workspace files to snapshot_id without modifying user .git state."""
        try:
            clean_id = snapshot_id.strip()
            if not self._is_valid_commit(clean_id) or not self.workspace_root.is_dir():
                return False
            if not self._stage_workspace():
                return False

            added_res = self._run_git("diff", "--name-only", "--diff-filter=A", clean_id)
            for rel_line in added_res.stdout.splitlines():
                rel = rel_line.strip()
                if not rel:
                    continue
                target_path = (self.workspace_root / rel).resolve()
                if (
                    target_path.is_relative_to(self.workspace_root)
                    and not target_path.is_relative_to(self.snapshot_git_dir)
                    and target_path.is_file()
                ):
                    target_path.chmod(0o666)
                    target_path.unlink()
                    self._prune_empty_parents(target_path.parent)

            tree_list = self._run_git("ls-tree", "-r", "--name-only", clean_id)
            if tree_list.returncode == 0 and tree_list.stdout.strip():
                for rel_track in tree_list.stdout.splitlines():
                    tp = (self.workspace_root / rel_track.strip()).resolve()
                    if tp.is_relative_to(self.workspace_root) and tp.is_file():
                        try:
                            tp.chmod(0o666)
                        except OSError:
                            logger.debug("Skipping chmod on %s", tp)
                co_res = self._run_git("checkout", "-f", clean_id, "--", ".")
                if co_res.returncode != 0:
                    logger.warning("Shadow git checkout failed: %s", co_res.stderr.strip())
                    return False

            self._run_git("read-tree", "--reset", clean_id)
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Failed to revert shadow snapshot %s: %s", snapshot_id, exc)
            return False

    def list_snapshots(self, limit: int = 20) -> list[SnapshotMetadata]:
        """List recent shadow snapshots newest-first."""
        if limit <= 0 or not self.snapshot_git_dir.exists():
            return []
        log_path = self.snapshot_git_dir / "snapshot_log.jsonl"
        if not log_path.exists():
            return []
        records: list[SnapshotMetadata] = []
        for raw_line in reversed(log_path.read_text(encoding="utf-8").splitlines()):
            line = raw_line.strip()
            if not line:
                continue
            data = json.loads(line)
            records.append(
                SnapshotMetadata(
                    snapshot_id=str(data["snapshot_id"]),
                    label=str(data.get("label", "")),
                    created_at=str(data.get("created_at", "")),
                )
            )
            if len(records) >= limit:
                break
        return records

    async def capture_snapshot_async(self, label: str = "") -> str | None:
        """Async wrapper around capture_snapshot."""
        return await asyncio.to_thread(self.capture_snapshot, label)

    async def diff_since_async(self, snapshot_id: str, *, max_chars: int = 4000) -> str:
        """Async wrapper around diff_since."""
        return await asyncio.to_thread(self.diff_since, snapshot_id, max_chars=max_chars)

    async def revert_to_async(self, snapshot_id: str) -> bool:
        """Async wrapper around revert_to."""
        return await asyncio.to_thread(self.revert_to, snapshot_id)

    async def list_snapshots_async(self, limit: int = 20) -> list[SnapshotMetadata]:
        """Async wrapper around list_snapshots."""
        return await asyncio.to_thread(self.list_snapshots, limit)


__all__ = ["SnapshotMetadata", "WorkspaceSnapshot"]
