"""
Physical Deliverables & State Verification Gate.
Probes physical filesystem and execution state before allowing an agent to claim
completion on file modification, code generation, or deliverable artifacts.
Eliminates narrative hallucination where an LLM asserts work is complete without actual disk presence.
"""

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger("TradingAgent.Harness.PhysicalDeliverableGate")

_DIRECT_VERIFICATION_TOOLS = frozenset(
    {"run_verification_gate", "verify_syntax", "execute_code", "run_pytest", "run_tests", "pytest"}
)
_SHELL_VERIFICATION_TOOLS = frozenset(
    {"run_terminal_command", "run_command", "terminal", "execute_terminal", "bash", "exec", "shell"}
)
_READ_ONLY_INSPECTION_VERBS = frozenset(
    {
        "",
        "echo",
        "true",
        "false",
        "rem",
        ":",
        "pwd",
        "ls",
        "ll",
        "la",
        "dir",
        "cd",
        "pushd",
        "popd",
        "cat",
        "head",
        "tail",
        "less",
        "more",
        "type",
        "which",
        "where",
        "whereis",
        "whoami",
        "hostname",
        "date",
        "time",
        "env",
        "printenv",
        "set",
        "stat",
        "file",
        "wc",
        "find",
        "fd",
        "rg",
        "grep",
        "tree",
        "get-childitem",
        "gci",
        "get-content",
        "gc",
        "get-location",
        "gl",
        "test-path",
        "select-string",
        "sls",
    }
)
_READ_ONLY_GIT_SUBCOMMANDS = frozenset({"status", "diff", "log", "show", "branch", "ls-files", "rev-parse", "tag"})


def is_substantive_verification_command(tool_name: str, tool_args: Optional[Dict[str, Any]] = None) -> bool:
    """Return True only when the verification tool ran a substantive check rather than a read-only/no-op command."""
    clean_tool = (tool_name or "").strip().lower()
    if clean_tool in _DIRECT_VERIFICATION_TOOLS:
        return True
    if clean_tool not in _SHELL_VERIFICATION_TOOLS:
        return False

    args = tool_args if isinstance(tool_args, dict) else {}
    raw_cmd = str(args.get("command") or args.get("cmd") or args.get("CommandLine") or "").strip()
    if not raw_cmd:
        return False

    segments = [seg.strip() for seg in re.split(r"(?:\|\||&&|;)", raw_cmd) if seg.strip()]
    for seg in segments:
        parts = seg.lower().split()
        verb = parts[0]
        if verb == "rtk" and len(parts) > 1:
            parts = parts[1:]
            verb = parts[0]
        if verb in _READ_ONLY_INSPECTION_VERBS:
            continue
        if verb == "git":
            subcmd = next((p for p in parts[1:] if not p.startswith("-")), "")
            if subcmd in _READ_ONLY_GIT_SUBCOMMANDS or not subcmd:
                continue
        if len(parts) == 2 and parts[1] in ("--version", "-v", "--help", "-h"):
            continue
        return True
    return False


@dataclass
class DeliverableVerdict:
    is_valid: bool
    status: str  # "verified", "missing_deliverable", "empty_file", "unverified_test"
    message: Optional[str] = None
    verified_paths: List[str] = field(default_factory=list)
    missing_paths: List[str] = field(default_factory=list)
    git_confirmed_paths: List[str] = field(default_factory=list)


class PhysicalDeliverableGate:
    """
    Physical Ground-Truth Probing Gate for Agent Harness Deliverables.
    Verifies that files claimed to be created or modified exist on disk, are non-empty,
    and match declared deliverable criteria using both OS filesystem probes and Git working tree snapshots.
    """

    FILE_MENTION_PATTERN = re.compile(
        r"(?:created|written|modified|edited|saved|generated|wrote\s+to|file)\s+[`'\"]([a-zA-Z0-9_\-./\\]+\.[a-zA-Z0-9]+)[`'\"]",
        re.IGNORECASE,
    )

    def __init__(self, workspace_root: Optional[str] = None):
        self._explicit_workspace_root = workspace_root
        self._initial_git_snapshot: Optional[Set[str]] = None

    @property
    def workspace_root(self) -> str:
        """Resolve explicit root, bound workspace ContextVar (e.g. SubagentWorktree), or CWD."""
        if self._explicit_workspace_root:
            return self._explicit_workspace_root
        from monika.application.analysis.tools.session_scope import get_active_workspace_cwd

        return get_active_workspace_cwd() or os.getcwd()

    @workspace_root.setter
    def workspace_root(self, value: Optional[str]) -> None:
        self._explicit_workspace_root = value

    async def capture_git_snapshot_async(self) -> Optional[Set[str]]:
        """Non-blocking wrapper for capture_git_snapshot inside async event loops."""
        import asyncio

        return await asyncio.to_thread(self.capture_git_snapshot)

    def capture_git_snapshot(self) -> Optional[Set[str]]:
        """Captures working tree porcelain status at turn start."""
        try:
            import subprocess

            res = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=self.workspace_root,
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0:
                snapshot = set()
                for line in res.stdout.splitlines():
                    if len(line) > 3:
                        snapshot.add(line[3:].strip().replace("/", os.sep))
                self._initial_git_snapshot = snapshot
                return snapshot
        except Exception as e:
            logger.debug(f"[PhysicalDeliverableGate] Git snapshot capture skipped: {e}")
        self._initial_git_snapshot = None
        return None

    async def get_git_diff_changes_async(self) -> Set[str]:
        """Non-blocking wrapper for get_git_diff_changes inside async event loops."""
        import asyncio

        return await asyncio.to_thread(self.get_git_diff_changes)

    def get_git_diff_changes(self) -> Set[str]:
        """Returns set of relative paths changed/created since start of turn."""
        try:
            import subprocess

            res = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=self.workspace_root,
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0:
                current_lines = set()
                for line in res.stdout.splitlines():
                    if len(line) > 3:
                        current_lines.add(line[3:].strip().replace("/", os.sep))
                if self._initial_git_snapshot is not None:
                    return current_lines - self._initial_git_snapshot
                return current_lines
        except Exception as e:
            logger.debug(f"[PhysicalDeliverableGate] Git diff detection skipped: {e}")
        return set()

    def resolve_path(self, path_str: str) -> Path:
        """Resolves path safely against workspace root and Monika data artifact directories."""
        clean = path_str.strip().strip("`'\"")
        p = Path(clean)
        if p.is_absolute():
            return p
        primary = Path(self.workspace_root) / p
        if primary.exists():
            return primary
        data_root = os.environ.get("MONIKA_DATA_DIR")
        candidates: List[Path] = []
        if data_root:
            dr = Path(data_root)
            candidates.extend([dr / p, dr / "user_scripts" / p.name, dr / "reports" / p.name])
        candidates.extend(
            [
                Path(self.workspace_root) / "data" / "user_scripts" / p.name,
                Path(self.workspace_root) / "data" / "reports" / p.name,
            ]
        )
        for cand in candidates:
            if cand.exists() and cand.is_file():
                return cand
        return primary

    def verify_file_deliverable(self, path_str: str, min_bytes: int = 1) -> DeliverableVerdict:
        """Probes a single file deliverable for existence and minimum size."""
        resolved = self.resolve_path(path_str)
        try:
            if not resolved.exists():
                return DeliverableVerdict(
                    is_valid=False,
                    status="missing_deliverable",
                    message=f"Claimed deliverable '{path_str}' does not exist on disk at {resolved}.",
                    missing_paths=[str(resolved)],
                )

            if not resolved.is_file():
                return DeliverableVerdict(
                    is_valid=False,
                    status="missing_deliverable",
                    message=f"Claimed deliverable '{path_str}' is a directory, not a regular file.",
                    missing_paths=[str(resolved)],
                )

            file_size = resolved.stat().st_size
            if file_size < min_bytes:
                return DeliverableVerdict(
                    is_valid=False,
                    status="empty_file",
                    message=f"Claimed deliverable '{path_str}' exists but is empty (0 bytes).",
                    missing_paths=[str(resolved)],
                )

            return DeliverableVerdict(
                is_valid=True,
                status="verified",
                message=f"Deliverable '{path_str}' verified ({file_size} bytes).",
                verified_paths=[str(resolved)],
            )
        except Exception as e:
            logger.warning(f"Error checking deliverable path {resolved}: {e}")
            return DeliverableVerdict(
                is_valid=False,
                status="missing_deliverable",
                message=f"Error checking deliverable '{path_str}': {e}",
                missing_paths=[str(resolved)],
            )

    def verify_deliverables_batch(self, paths: List[str], min_bytes: int = 1) -> DeliverableVerdict:
        """Probes multiple deliverables, collecting verified and missing paths."""
        verified: List[str] = []
        missing: List[str] = []

        for p in paths:
            res = self.verify_file_deliverable(p, min_bytes=min_bytes)
            if res.is_valid:
                verified.extend(res.verified_paths)
            else:
                missing.extend(res.missing_paths)

        if missing:
            return DeliverableVerdict(
                is_valid=False,
                status="missing_deliverable",
                message=f"{len(missing)} deliverable(s) missing or empty on disk: {', '.join(missing)}",
                verified_paths=verified,
                missing_paths=missing,
            )

        return DeliverableVerdict(
            is_valid=True,
            status="verified",
            message=f"All {len(verified)} deliverable(s) verified on disk.",
            verified_paths=verified,
        )

    async def audit_claimed_completion_async(
        self,
        response_text: str,
        touched_files: Optional[List[str]] = None,
        ledger: Optional[Any] = None,
    ) -> DeliverableVerdict:
        """Non-blocking completion audit that offloads git status/path verification to a worker thread."""
        import asyncio

        return await asyncio.to_thread(
            self.audit_claimed_completion,
            response_text,
            touched_files,
            ledger,
        )

    def audit_claimed_completion(
        self,
        response_text: str,
        touched_files: Optional[List[str]] = None,
        ledger: Optional[Any] = None,
    ) -> DeliverableVerdict:
        """
        Audits model response text for claimed file operations.
        Validates that any file stated as created or modified actually exists on disk.
        """
        if response_text and re.search(
            r"\b(menunggu\s+konfirmasi|pending\s+confirmation|awaiting\s+(?:user\s+)?approval|pending_action|hitl)\b",
            response_text,
            re.IGNORECASE,
        ):
            return DeliverableVerdict(
                is_valid=True,
                status="verified",
                message="File write deferred pending HITL confirmation.",
            )

        paths_to_check = set(touched_files or [])

        # Extract file mentions from response text if declaring completion
        if response_text:
            matches = self.FILE_MENTION_PATTERN.findall(response_text)
            for m in matches:
                # Filter out obvious false positives like URLs, package dirs, or temporary spill artifacts
                norm_m = m.replace("\\", "/")
                if (
                    not norm_m.startswith(("http://", "https://", "venv", "site-packages"))
                    and "tool_results/" not in norm_m
                    and "tool_spill/" not in norm_m
                    and "/spill/" not in norm_m
                    and not norm_m.startswith("spill/")
                    and not norm_m.endswith(".tmp")
                    and "." in m
                ):
                    paths_to_check.add(m)

        # Deduplicate bare filenames that already match a fuller verified path in the same batch
        full_basenames = {
            Path(p).name for p in paths_to_check if ("/" in p or "\\" in p) and self.resolve_path(p).exists()
        }
        if full_basenames:
            paths_to_check = {
                p for p in paths_to_check if ("/" in p or "\\" in p) or Path(p).name not in full_basenames
            }

        if not paths_to_check:
            return DeliverableVerdict(is_valid=True, status="verified", message="No file deliverables claimed.")

        verdict = self.verify_deliverables_batch(list(paths_to_check))
        if not verdict.is_valid:
            logger.warning(f"[PhysicalDeliverableGate] Falsification detected: {verdict.message}")
            verdict.message = (
                f"[PHYSICAL DELIVERABLE GATE]: You asserted completion on deliverable(s), but the following "
                f"file(s) are missing or empty on disk: {', '.join(verdict.missing_paths)}. "
                f"Inspect the workspace and physically create or write the files before claiming task completion."
            )
        else:
            # Check git changes to confirm files modified in working tree
            git_changes = self.get_git_diff_changes()
            git_confirmed = []
            for p in verdict.verified_paths:
                try:
                    rel = os.path.relpath(p, self.workspace_root).replace("/", os.sep)
                    if rel in git_changes or any(rel.endswith(gc) for gc in git_changes):
                        git_confirmed.append(p)
                except Exception as exc:
                    logger.debug("PhysicalDeliverableGate git relpath check skipped for %s: %s", p, exc)
            verdict.git_confirmed_paths = git_confirmed
            if ledger is not None and hasattr(ledger, "record_general_evidence"):
                for p in verdict.verified_paths:
                    ledger.record_general_evidence(
                        category="file_mutation",
                        target=str(p),
                        status="passed",
                        details={"git_confirmed": p in git_confirmed},
                    )
        return verdict
