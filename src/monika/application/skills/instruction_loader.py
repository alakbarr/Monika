"""
Hierarchical Workspace Instruction Loader (`AGENTS.md` & `.monika/instructions.md`).

Walks upward from the active working directory to the repository root (`.git`),
caching parsed files by `(path, mtime_ns, sha256)` so unchanged files never cause
redundant disk I/O or KV-cache invalidation.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple


_CANDIDATE_REL_PATHS: Tuple[str, ...] = (
    "AGENTS.md",
    ".monika/instructions.md",
)

# Cache keyed by resolved path string -> (mtime_ns, sha256_hex, content)
_FILE_CACHE: Dict[str, Tuple[int, str, str]] = {}


@dataclass(frozen=True, slots=True)
class LoadedInstructionFile:
    """Immutable record of a loaded workspace instruction file."""

    path: Path
    sha256: str
    content: str


def find_git_root(start_dir: Path) -> Optional[Path]:
    """Walk upward from `start_dir` to find the nearest directory containing `.git`."""
    current = start_dir.resolve()
    while True:
        if (current / ".git").exists():
            return current
        parent = current.parent
        if parent == current:
            return None
        current = parent


def _read_cached_file(path: Path) -> Optional[LoadedInstructionFile]:
    if not path.is_file():
        return None
    try:
        stat = path.stat()
        mtime_ns = int(stat.st_mtime_ns)
    except OSError:
        return None

    key = str(path.resolve())
    cached = _FILE_CACHE.get(key)
    if cached is not None and cached[0] == mtime_ns:
        return LoadedInstructionFile(path=path, sha256=cached[1], content=cached[2])

    try:
        raw_bytes = path.read_bytes()
        raw = raw_bytes.decode("utf-8", errors="replace").strip()
    except OSError:
        return None
    if not raw:
        return None

    digest = hashlib.sha256(raw_bytes).hexdigest()
    if len(_FILE_CACHE) >= 256:
        _FILE_CACHE.pop(next(iter(_FILE_CACHE)), None)
    _FILE_CACHE[key] = (mtime_ns, digest, raw)
    return LoadedInstructionFile(path=path, sha256=digest, content=raw)


def load_workspace_instructions(
    cwd: Optional[Path] = None,
    stop_at_root: Optional[Path] = None,
) -> List[LoadedInstructionFile]:
    """
    Collect `AGENTS.md` and `.monika/instructions.md` from repo root down to `cwd`.
    Returns files ordered from outermost root to innermost `cwd` for deterministic priority.
    """
    start = (cwd or Path.cwd()).resolve()
    root = stop_at_root.resolve() if stop_at_root is not None else find_git_root(start)

    dirs: List[Path] = []
    current = start
    while True:
        dirs.append(current)
        if root is not None and current == root:
            break
        parent = current.parent
        if parent == current:
            break
        if root is None and len(dirs) >= 8:
            # Without a .git boundary, cap upward walk to avoid scanning filesystem root
            break
        current = parent

    dirs.reverse()
    loaded: List[LoadedInstructionFile] = []
    seen_paths: set[str] = set()
    for d in dirs:
        for rel in _CANDIDATE_REL_PATHS:
            candidate = (d / rel).resolve()
            c_key = str(candidate)
            if c_key in seen_paths:
                continue
            seen_paths.add(c_key)
            item = _read_cached_file(candidate)
            if item is not None:
                loaded.append(item)
    return loaded


def build_instruction_reminder(
    cwd: Optional[Path] = None,
    stop_at_root: Optional[Path] = None,
) -> Tuple[str, str]:
    """
    Render loaded workspace instructions into a tail `<system-reminder>` block
    and return `(reminder_text, aggregate_sha256)`. Returns `("", "")` if none found.
    """
    items = load_workspace_instructions(cwd=cwd, stop_at_root=stop_at_root)
    if not items:
        return "", ""

    sections: List[str] = ['<system-reminder type="workspace-instructions">']
    hasher = hashlib.sha256()
    for item in items:
        hasher.update(item.sha256.encode("ascii"))
        safe_path = item.path.as_posix().replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
        safe_content = item.content.replace("</instruction_file>", "&lt;/instruction_file&gt;").replace(
            "</system-reminder>", "&lt;/system-reminder&gt;"
        )
        sections.append(f'<instruction_file path="{safe_path}" sha256="{item.sha256[:12]}">')
        sections.append(safe_content)
        sections.append("</instruction_file>")
    sections.append("</system-reminder>")
    return "\n".join(sections), hasher.hexdigest()


def clear_instruction_cache() -> None:
    """Clear the module-level `(mtime_ns, sha256)` cache (intended for tests)."""
    _FILE_CACHE.clear()
