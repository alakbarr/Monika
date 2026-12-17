# ==============================================================================
# File: infrastructure/lsp/models.py
# ==============================================================================

"""LSP dataclasses, URI/path converters, and fail-closed workspace bounds validation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Dict, List, Optional, Union
import urllib.parse

from monika.core.security.nt_guard import SecurityViolationError, assert_safe_nt_path
from monika.core.security.terminal_guard import assert_safe_read_path, is_secret_credential_file

_MAX_CONTENT_LENGTH_BYTES = 16 * 1024 * 1024  # 16 MiB JSON-RPC frame safety cap
_MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB source document read/parse cap
_MAX_OPENED_FILES = 64  # Bounded LRU of active textDocument/didOpen URIs
_MAX_HEADER_LINES = 32
_MAX_RESTART_BACKOFF_SECONDS = 30.0
_PRUNE_DIRS = frozenset({".git", "venv", ".venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache"})


@dataclass
class LspPosition:
    """Zero-based line and character position within a document."""

    line: int
    character: int


@dataclass
class LspRange:
    """Text range enclosed by start and end positions."""

    start: LspPosition
    end: LspPosition


@dataclass
class LspLocation:
    """Identifies a location in a resource file."""

    uri: str
    range: LspRange
    path: Optional[str] = None


@dataclass
class LspQueryResult:
    """Canonical result object returned by LSP queries."""

    status: str  # "ok" or "error"
    operation: str
    server: str
    locations: List[Dict[str, Any]] = field(default_factory=list)
    hover_text: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def path_to_uri(file_path: Union[str, Path]) -> str:
    """Convert a local filesystem path to a standard file:// URI."""
    return Path(file_path).resolve().as_uri()


def uri_to_path(uri: str) -> str:
    """Convert a file:// URI to a normalized local filesystem path."""
    parsed = urllib.parse.urlparse(uri)
    raw_path = urllib.parse.unquote(parsed.path)
    if sys.platform == "win32" and raw_path.startswith("/") and len(raw_path) > 2 and raw_path[2] == ":":
        raw_path = raw_path[1:]
        raw_path = raw_path[0].upper() + raw_path[1:]
    return os.path.normpath(raw_path)


def read_bounded_text(file_path: Path, max_bytes: int = _MAX_FILE_BYTES) -> str:
    """Synchronously read a UTF-8 file up to max_bytes without blocking large payloads."""
    size = file_path.stat().st_size
    if size > max_bytes:
        raise ValueError(f"File exceeds {max_bytes} byte LSP size cap ({size} bytes): {file_path}")
    raw = file_path.read_bytes()
    if len(raw) > max_bytes:
        raise ValueError(f"File exceeds {max_bytes} byte LSP size cap ({len(raw)} bytes): {file_path}")
    return raw.decode("utf-8", errors="replace")


def to_lsp_position(text: str, line: int, character: int, position_encoding: str) -> Dict[str, int]:
    """Convert 1-based line/codepoint column to 0-based LSP position for negotiated encoding."""
    zero_line = max(0, line - 1)
    lines = text.splitlines()
    if not lines or zero_line >= len(lines):
        return {"line": zero_line, "character": max(0, character - 1)}
    line_str = lines[zero_line]
    col_idx = max(0, min(character - 1, len(line_str)))
    prefix = line_str[:col_idx]
    enc = position_encoding.lower()
    if enc == "utf-16":
        lsp_char = len(prefix.encode("utf-16-le")) // 2
    elif enc == "utf-8":
        lsp_char = len(prefix.encode("utf-8"))
    else:
        lsp_char = col_idx
    return {"line": zero_line, "character": lsp_char}


def validate_workspace_file(
    raw_path: Union[str, Path],
    workspace_root: Path,
    *,
    allow_temp_dir: bool = False,
) -> Path:
    """Validate target path resolves inside workspace_root (or temp dir when defaulted) without touching secrets."""
    raw_clean = assert_safe_nt_path(raw_path)
    resolved_root = workspace_root.resolve()
    candidate = Path(raw_clean)
    if not candidate.is_absolute():
        candidate = resolved_root / candidate

    safe_root_str = str(resolved_root)
    if allow_temp_dir:
        temp_root = Path(tempfile.gettempdir()).resolve()
        try:
            candidate_resolved = candidate.resolve()
            if not candidate_resolved.is_relative_to(resolved_root) and candidate_resolved.is_relative_to(temp_root):
                safe_root_str = str(temp_root)
        except OSError as exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("LSP temp root path resolution skipped: %s", exc)

    safe_str = assert_safe_read_path(str(candidate), safe_root=safe_root_str)
    resolved = Path(safe_str).resolve()
    if is_secret_credential_file(resolved.name) or any(part == ".git" for part in resolved.parts):
        raise SecurityViolationError(f"Access denied to protected workspace file: {resolved}")
    return resolved


__all__ = [
    "LspLocation",
    "LspPosition",
    "LspQueryResult",
    "LspRange",
    "_MAX_CONTENT_LENGTH_BYTES",
    "_MAX_FILE_BYTES",
    "_MAX_HEADER_LINES",
    "_MAX_OPENED_FILES",
    "_MAX_RESTART_BACKOFF_SECONDS",
    "_PRUNE_DIRS",
    "path_to_uri",
    "read_bounded_text",
    "to_lsp_position",
    "uri_to_path",
    "validate_workspace_file",
]
