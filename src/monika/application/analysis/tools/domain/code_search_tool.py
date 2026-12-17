# ==============================================================================
# File: analysis/tools/domain/code_search_tool.py
# ==============================================================================

"""
High-Performance Code Search & Regex Navigation Tool.
Institutional-grade software engineering developer tools for Monika.

Provides fast regex and keyword pattern search across the codebase with:
  1. Automatic exclusion of build artifacts, virtualenvs, .git, and binary files.
  2. Precision line windowing and context snippet extraction.
  3. Bounded result limits to prevent token context saturation.
  4. Integration with unified_tool_registry.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.security.log_redactor import redact_sensitive_text
from monika.core.security.terminal_guard import (
    PROTECTED_DIRECTORIES,
    assert_safe_read_path,
    is_secret_credential_file,
)

logger = logging.getLogger("TradingAgent.Tools.CodeSearch")

_DEFAULT_IGNORE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    "node_modules",
    "venv",
    ".venv",
    "env",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    "alembic",
    ".idea",
    ".vscode",
}

_BINARY_EXTENSIONS = {
    ".pyc",
    ".pyd",
    ".pyo",
    ".so",
    ".dll",
    ".dylib",
    ".exe",
    ".bin",
    ".dat",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".pdf",
    ".tar",
    ".zip",
    ".gz",
    ".parquet",
    ".feather",
}


class CodeSearchInput(BaseModel):
    """Input parameters for searching code patterns."""

    pattern: str = Field(..., description="The substring or regex pattern to search for across files.")
    path: str = Field(".", description="Directory or file path to search within (default current directory).")
    file_pattern: Optional[str] = Field(
        None, description="Optional glob pattern to filter filenames (e.g. '*.py', '*.ts', '*.yaml')."
    )
    max_results: int = Field(30, ge=1, le=200, description="Maximum number of search matches to return (default 30).")
    context_lines: int = Field(
        2, ge=0, le=10, description="Number of context lines before and after each match (default 2)."
    )
    is_regex: bool = Field(True, description="If True, treats pattern as regular expression; if False, literal string.")


def sample_across_top_level(matches: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """
    Sample search results round-robin across top-level directories so a single
    dense/noisy directory does not monopolize all returned results.
    """
    if len(matches) <= limit or limit <= 0:
        return matches[:limit]

    groups: Dict[str, List[Dict[str, Any]]] = {}
    for m in matches:
        file_path = m.get("file", "")
        clean_path = file_path.replace("\\", "/").lstrip("/")
        parts = clean_path.split("/")
        top_level = parts[0] if len(parts) > 1 else "."
        if top_level not in groups:
            groups[top_level] = []
        groups[top_level].append(m)

    sampled: List[Dict[str, Any]] = []
    group_keys = list(groups.keys())
    while len(sampled) < limit and any(groups[k] for k in group_keys):
        for k in group_keys:
            if groups[k]:
                sampled.append(groups[k].pop(0))
                if len(sampled) >= limit:
                    break

    return sampled


def _is_secret_search_filename(name: str) -> bool:
    """Block secrets and unredacted settings variants while keeping .example files readable."""
    low = name.lower()
    return is_secret_credential_file(low) or low.startswith("settings.yaml") or low.startswith("settings.yml")


def _is_blocked_search_path(fpath: Path, root_resolved: Path) -> bool:
    """Fail closed on secret files, protected dirs, or symlink escapes outside search root."""
    try:
        if fpath.is_symlink():
            return True
        resolved = fpath.resolve()
        rel = resolved.relative_to(root_resolved)
    except OSError, ValueError:
        return True

    if _is_secret_search_filename(resolved.name):
        return True

    for part in rel.parts[:-1]:
        low_part = part.lower()
        if low_part.startswith(".") or low_part in PROTECTED_DIRECTORIES or low_part in _DEFAULT_IGNORE_DIRS:
            return True
    return False


def _resolve_safe_search_root(base_path: str) -> Path:
    """Validate search base path against repo/temp containment, symlinks, and secret files."""
    raw = str(base_path or "").strip()
    low = raw.lower()
    if low.startswith(("\\\\?\\", "\\\\.\\", "\\??\\", "file://", "smb://")):
        raise PermissionError(f"Rejected unsafe namespace path: {base_path}")
    candidate = Path(raw)
    if candidate.is_symlink():
        raise PermissionError(f"Symlink target rejected: {base_path}")
    # Check directory anchor with assert_safe_read_path so regular binary test files like 'nul.txt' inside tmp_path remain skippable
    anchor = candidate.parent if candidate.suffix else candidate
    assert_safe_read_path(str(anchor))
    root = candidate.resolve()
    if root.is_symlink():
        raise PermissionError(f"Symlink target rejected: {base_path}")
    if _is_secret_search_filename(root.name):
        raise PermissionError(f"Access denied to sensitive file: {root.name}")
    return root


class CodeSearchEngine:
    """Core search engine scanning filesystem directories with safety filters."""

    sample_across_top_level = staticmethod(sample_across_top_level)

    @classmethod
    def is_binary_file(cls, path: Path) -> bool:
        if path.suffix.lower() in _BINARY_EXTENSIONS:
            return True
        try:
            with open(path, "rb") as f:
                chunk = f.read(1024)
                if b"\x00" in chunk:
                    return True
        except Exception:
            return True
        return False

    @classmethod
    def search(
        cls,
        pattern: str,
        base_path: str = ".",
        file_pattern: Optional[str] = None,
        max_results: int = 30,
        context_lines: int = 2,
        is_regex: bool = True,
    ) -> List[Dict[str, Any]]:
        """Scans filesystem and returns structured search matches with context."""
        root = _resolve_safe_search_root(base_path)
        if not root.exists():
            return []

        flags = re.IGNORECASE
        if is_regex:
            try:
                regex = re.compile(pattern, flags)
            except re.error as exc:
                raise ValueError(f"Invalid regular expression pattern: {exc}") from exc
        else:
            regex = re.compile(re.escape(pattern), flags)

        matches: List[Dict[str, Any]] = []

        files_to_scan: List[Path] = []
        if root.is_file():
            files_to_scan.append(root)
        else:
            for dirpath, dirnames, filenames in os.walk(root):
                # Filter out ignored, protected, hidden, and symlink directories in-place
                dirnames[:] = [
                    d
                    for d in dirnames
                    if d not in _DEFAULT_IGNORE_DIRS
                    and d.lower() not in PROTECTED_DIRECTORIES
                    and not d.startswith(".")
                    and not (Path(dirpath) / d).is_symlink()
                ]
                for fname in filenames:
                    fpath = Path(dirpath) / fname
                    if _is_blocked_search_path(fpath, root):
                        continue
                    if file_pattern and not fpath.match(file_pattern):
                        continue
                    if fpath.suffix.lower() in _BINARY_EXTENSIONS:
                        continue
                    files_to_scan.append(fpath)

        candidate_cap = max_results * 5
        for fpath in files_to_scan:
            if len(matches) >= candidate_cap:
                break

            if cls.is_binary_file(fpath):
                continue

            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()
            except Exception as exc:
                logger.debug("Skipping unreadable file %s during code search: %s", fpath, exc)
                continue

            for idx, line in enumerate(lines):
                if len(matches) >= candidate_cap:
                    break

                if regex.search(line):
                    start_ctx = max(0, idx - context_lines)
                    end_ctx = min(len(lines), idx + context_lines + 1)
                    snippet = lines[start_ctx:end_ctx]

                    # Format relative path for concise output
                    try:
                        rel_path = fpath.relative_to(Path.cwd()).as_posix()
                    except ValueError:
                        rel_path = fpath.as_posix()

                    matches.append(
                        {
                            "file": rel_path,
                            "line_number": idx + 1,
                            "line_content": redact_sensitive_text(line.rstrip("\r\n")),
                            "snippet": redact_sensitive_text("".join(snippet)),
                        }
                    )

        if len(matches) > max_results:
            matches = sample_across_top_level(matches, max_results)

        return matches


async def _search_with_ripgrep(
    pattern: str,
    base_path: str,
    file_pattern: Optional[str],
    max_results: int,
    context_lines: int,
    is_regex: bool,
) -> Optional[List[Dict[str, Any]]]:
    """Prefer local `rg` binary when available; return None to trigger pure-Python fallback."""
    import shutil
    import json

    root_resolved = _resolve_safe_search_root(base_path)
    safe_base = str(root_resolved)

    rg_bin = shutil.which("rg")
    if not rg_bin:
        return None

    cmd = [
        rg_bin,
        "--json",
        "--no-follow",
        "--max-count",
        str(max_results * 2),
        "--context",
        str(context_lines),
    ]
    for blocked_glob in (
        "!.env",
        "!.env.local",
        "!.env.prod*",
        "!.env.dev*",
        "!.env.staging*",
        "!.env.backup*",
        "!settings.yaml*",
        "!settings.yml*",
        "!*.key",
        "!*.pem",
        "!*credentials*.json",
    ):
        cmd.extend(["--glob", blocked_glob])
    if not is_regex:
        cmd.append("--fixed-strings")
    if file_pattern:
        clean_fp = file_pattern.strip()
        if clean_fp.startswith("-"):
            raise ValueError("Invalid file_pattern: leading '-' is disallowed.")
        cmd.extend(["--glob", clean_fp])
    cmd.extend(["--", pattern, safe_base])

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=30.0)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return None

    if proc.returncode not in (0, 1):
        return None

    matches: List[Dict[str, Any]] = []
    block_anchor = root_resolved.parent if root_resolved.is_file() else root_resolved
    for raw_line in stdout_bytes.decode("utf-8", errors="replace").splitlines():
        if not raw_line.strip():
            continue
        try:
            evt = json.loads(raw_line)
        except Exception as exc:
            logger.debug("Skipping malformed ripgrep JSON line: %s", exc)
            continue
        if evt.get("type") != "match":
            continue
        data = evt.get("data") or {}
        path_text = str((data.get("path") or {}).get("text") or "")
        candidate_path = Path(path_text)
        if not candidate_path.is_absolute():
            candidate_path = block_anchor / candidate_path
        if _is_blocked_search_path(candidate_path, block_anchor):
            continue
        line_num = int(data.get("line_number") or 0)
        line_text = redact_sensitive_text(str((data.get("lines") or {}).get("text") or "").rstrip("\r\n"))
        matches.append(
            {
                "file": path_text,
                "line_number": line_num,
                "line_content": line_text,
                "snippet": line_text,
            }
        )
        if len(matches) >= max_results * 5:
            break

    if len(matches) > max_results:
        matches = sample_across_top_level(matches, max_results)
    return matches


@unified_tool_registry.register(
    name="search_files",
    category="FILESYSTEM",
    input_model=CodeSearchInput,
    input_examples=[
        {
            "pattern": "class RiskGate",
            "path": "src/monika/domain",
            "file_pattern": "*.py",
            "max_results": 20,
            "context_lines": 2,
            "is_regex": False,
        },
        {
            "pattern": "def calculate_.*size",
            "path": "src/monika",
            "file_pattern": "*.py",
            "is_regex": True,
        },
    ],
)
async def handle_search_files(
    params: CodeSearchInput,
    context: Optional[Any] = None,
) -> str:
    """Fast regex and keyword code search across codebase files with context windowing."""
    from monika.application.analysis.tools.session_scope import resolve_workspace_path

    effective_base_path = resolve_workspace_path(params.path, context=context)
    try:
        assert_safe_read_path(effective_base_path)
        results = await _search_with_ripgrep(
            pattern=params.pattern,
            base_path=effective_base_path,
            file_pattern=params.file_pattern,
            max_results=params.max_results,
            context_lines=params.context_lines,
            is_regex=params.is_regex,
        )
        if results is None:
            results = await asyncio.to_thread(
                CodeSearchEngine.search,
                pattern=params.pattern,
                base_path=effective_base_path,
                file_pattern=params.file_pattern,
                max_results=params.max_results,
                context_lines=params.context_lines,
                is_regex=params.is_regex,
            )
    except Exception as exc:
        return f"[ERROR] Code search failed: {exc}"

    if not results:
        return f"[SEARCH RESULTS] No matches found for '{params.pattern}' in '{params.path}'."

    output_lines = [f"[SEARCH RESULTS] Found {len(results)} matches for '{params.pattern}':", ""]
    for r in results:
        output_lines.append(f"File: {r['file']}:{r['line_number']}")
        output_lines.append("```")
        output_lines.append(r["snippet"].rstrip())
        output_lines.append("```")
        output_lines.append("")

    return "\n".join(output_lines)
