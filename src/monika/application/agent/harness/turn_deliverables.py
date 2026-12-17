# ==============================================================================
# Package: monika.application.agent.harness
# File: turn_deliverables.py
# ==============================================================================

"""
Turn Deliverables & Git Working Tree Diff Tracker.
Provides structured deliverables reporting, git working tree snapshotting,
and unified diff extraction across agent turn execution cycles:
  - Takes git status snapshot at turn start.
  - Automatically captures modified, added, and deleted files at turn end.
  - Generates unified diff hunks for verified changes.
  - Exposes present_deliverables tool for institutional-grade agent deliverables reporting.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.Harness.TurnDeliverables")


@dataclass
class FileDiffHunk:
    """Represents modified file diff information."""

    path: str
    status: str  # "modified", "created", "deleted"
    insertions: int = 0
    deletions: int = 0
    hunks_preview: str = ""


@dataclass
class TurnDeliverablesSnapshot:
    """Encapsulates verified working tree changes and deliverables metadata."""

    title: str
    summary: str
    files: List[FileDiffHunk] = field(default_factory=list)
    verification_evidence: Optional[str] = None
    next_steps: List[str] = field(default_factory=list)
    timestamp_utc: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TurnDeliverablesTracker:
    """Manages git working tree snapshots and diff calculations across turns."""

    def __init__(self, workspace_root: Optional[Path] = None):
        self.workspace_root = workspace_root or Path(os.getcwd()).resolve()
        self._initial_status: Dict[str, str] = {}
        self._git_available: bool = shutil.which("git") is not None

    def capture_turn_start(self) -> None:
        """Records initial git working tree status."""
        if not self._git_available:
            return
        try:
            res = subprocess.run(
                ["git", "status", "--porcelain", "-uall"],
                cwd=str(self.workspace_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
                timeout=5.0,
            )
            self._initial_status.clear()
            for line in res.stdout.splitlines():
                if len(line) >= 4:
                    status_code = line[:2].strip()
                    file_path = line[3:].strip().strip('"')
                    self._initial_status[file_path] = status_code
        except Exception as e:
            logger.debug(f"[TurnDeliverablesTracker] Failed to capture git status: {e}")

    def compute_turn_diff(self, target_files: Optional[List[str]] = None) -> List[FileDiffHunk]:
        """Calculates unified diffs and file statuses since turn start or for target files."""
        if not self._git_available:
            return []

        hunks: List[FileDiffHunk] = []
        try:
            # 1. Identify changed files via git status (including untracked files inside new dirs)
            res = subprocess.run(
                ["git", "status", "--porcelain", "-uall"],
                cwd=str(self.workspace_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
                timeout=5.0,
            )
            current_status: Dict[str, str] = {}
            for line in res.stdout.splitlines():
                if len(line) >= 4:
                    code = line[:2].strip()
                    f_path = line[3:].strip().strip('"')
                    current_status[f_path] = code

            candidates = set(current_status.keys())
            if target_files:
                # Add normalized target files
                for tf in target_files:
                    try:
                        rel = Path(tf).resolve().relative_to(self.workspace_root)
                        candidates.add(str(rel).replace("\\", "/"))
                    except ValueError:
                        candidates.add(tf.replace("\\", "/"))

            for file_path in sorted(candidates):
                code = current_status.get(file_path, "M")
                status = "modified"
                if "?" in code or "A" in code:
                    status = "created"
                elif "D" in code:
                    status = "deleted"

                # Extract diff statistics (count lines directly for untracked created files)
                diff_text = ""
                ins = 0
                dels = 0
                if status == "created" and "?" in code:
                    abs_new = self.workspace_root / file_path
                    if abs_new.is_file():
                        try:
                            new_lines = abs_new.read_text(encoding="utf-8", errors="replace").splitlines()
                            ins = len(new_lines)
                            diff_text = "\n".join(f"+{ln}" for ln in new_lines)
                        except OSError as exc:
                            logger.debug("Deliverable new-file diff preview skipped for %s: %s", abs_new, exc)
                else:
                    diff_cmd = ["git", "diff", "--", file_path]
                    diff_res = subprocess.run(
                        diff_cmd,
                        cwd=str(self.workspace_root),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        check=False,
                        timeout=5.0,
                    )
                    diff_text = diff_res.stdout
                    for d_line in diff_text.splitlines():
                        if d_line.startswith("+") and not d_line.startswith("+++"):
                            ins += 1
                        elif d_line.startswith("-") and not d_line.startswith("---"):
                            dels += 1

                # Truncate preview to 40 lines
                preview_lines = diff_text.splitlines()[:40]
                preview = "\n".join(preview_lines)
                if len(diff_text.splitlines()) > 40:
                    preview += f"\n... [{len(diff_text.splitlines()) - 40} more diff lines omitted]"

                hunks.append(
                    FileDiffHunk(
                        path=file_path,
                        status=status,
                        insertions=ins,
                        deletions=dels,
                        hunks_preview=preview,
                    )
                )
        except Exception as e:
            logger.debug(f"[TurnDeliverablesTracker] Error computing turn diff: {e}")

        return hunks


_GLOBAL_DELIVERABLES_TRACKER = TurnDeliverablesTracker()


def get_turn_deliverables_tracker() -> TurnDeliverablesTracker:
    """Return process singleton TurnDeliverablesTracker."""
    return _GLOBAL_DELIVERABLES_TRACKER


class PresentDeliverablesInput(BaseModel):
    """Input parameters for presenting verified deliverables at turn conclusion."""

    title: str = Field(..., description="Short summary title of the deliverables report.")
    summary: str = Field(..., description="Comprehensive markdown description of completed tasks and changes.")
    files_modified: Optional[List[str]] = Field(
        default_factory=list, description="List of file paths created, modified, or deleted during the turn."
    )
    verification_evidence: Optional[str] = Field(
        None, description="Verbatim execution output or test results proving correctness (e.g. pytest summary)."
    )
    next_steps: Optional[List[str]] = Field(
        default_factory=list, description="List of recommended follow-up actions or deployment considerations."
    )


@unified_tool_registry.register(
    name="present_deliverables",
    category="SYSTEM",
    input_model=PresentDeliverablesInput,
)
async def handle_present_deliverables(
    params: PresentDeliverablesInput,
    context: Optional[Any] = None,
) -> str:
    """Compile and present verified deliverables with git diff hunks and execution evidence."""
    from datetime import datetime, timezone

    tracker = get_turn_deliverables_tracker()
    file_hunks = await asyncio.to_thread(tracker.compute_turn_diff, target_files=params.files_modified)

    snapshot = TurnDeliverablesSnapshot(
        title=params.title,
        summary=params.summary,
        files=file_hunks,
        verification_evidence=params.verification_evidence,
        next_steps=params.next_steps or [],
        timestamp_utc=datetime.now(timezone.utc).isoformat(),
    )

    return json.dumps(
        {
            "status": "ok",
            "deliverables": snapshot.to_dict(),
            "message": f"Deliverables '{params.title}' recorded with {len(file_hunks)} file diff hunks.",
        },
        indent=2,
    )
