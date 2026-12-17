# ==============================================================================
# File: analysis/tools/file_patch_engine.py
# ==============================================================================

"""
Universal File Patch Engine, 9-Stage Fuzzy Matcher & Stale-Overwrite Guard.
Provides 9-stage progressive fuzzy matching, stale-overwrite read tracking,
in-process post-edit syntax linting, and multi-file V4A unified patch execution.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import difflib
import hashlib
import logging
import os
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

from monika.application.analysis.tools._file_patch_applier import (
    PatchOperation,
    SyntaxLinter,
    V4APatchParser,
    engine_apply_multi_patch,
    engine_patch_file,
    engine_read_file,
    engine_write_file,
    match_block_anchor,
    match_context_aware,
    match_escape_normalized,
    match_trimmed_boundary,
    match_unicode_normalized,
    resolve_op_path,
)
from monika.application.analysis.tools.session_scope import (
    DEFAULT_TOOL_SESSION_ID,
    get_or_create_session_slot,
)

logger = logging.getLogger("TradingAgent.Tools.FilePatchEngine")


@dataclass
class FileReadRecord:
    path: str
    mtime: float
    sha256: str
    read_timestamp: float


# Session File Observation Tracking (ObservedStateGate pattern)
_OBSERVED_FILES: Dict[str, Tuple[int, int, bool]] = {}
_SESSION_OBSERVED_FILES: OrderedDict[str, Dict[str, Tuple[int, int, bool]]] = OrderedDict(
    [(DEFAULT_TOOL_SESSION_ID, _OBSERVED_FILES)]
)
_FILE_LOCKS: Dict[str, threading.Lock] = {}
_GLOBAL_FILE_LOCK = threading.Lock()


def _get_observed_files_store(session_id: Optional[str] = None) -> Dict[str, Tuple[int, int, bool]]:
    """Return the session-scoped observed-files map preserving _OBSERVED_FILES for default."""
    return get_or_create_session_slot(
        _SESSION_OBSERVED_FILES,
        _OBSERVED_FILES,
        dict,
        session_id=session_id,
        lock=_GLOBAL_FILE_LOCK,
    )


def _get_file_lock(canonical_path: str) -> threading.Lock:
    with _GLOBAL_FILE_LOCK:
        if canonical_path not in _FILE_LOCKS:
            _FILE_LOCKS[canonical_path] = threading.Lock()
        return _FILE_LOCKS[canonical_path]


def record_file_observation(path: str, *, truncated: bool = False, session_id: Optional[str] = None) -> None:
    """Record session file observation tracking (mtime_ns, size, truncated)."""
    norm_path = os.path.normcase(os.path.abspath(str(path)))
    if os.path.exists(norm_path):
        try:
            st = os.stat(norm_path)
            observed = _get_observed_files_store(session_id=session_id)
            with _GLOBAL_FILE_LOCK:
                observed[norm_path] = (st.st_mtime_ns, st.st_size, bool(truncated))
        except OSError as exc:
            logger.debug("Could not stat observed file %s: %s", norm_path, exc)


def check_file_observation(
    path: str, require_prior_read: bool = False, *, session_id: Optional[str] = None
) -> Tuple[bool, Optional[str]]:
    """Check whether a file was previously observed and whether its disk state has changed externally."""
    norm_path = os.path.normcase(os.path.abspath(str(path)))
    if not os.path.exists(norm_path):
        return True, None

    observed = _get_observed_files_store(session_id=session_id)
    with _GLOBAL_FILE_LOCK:
        entry = observed.get(norm_path)

    if entry is None:
        if require_prior_read:
            return (
                False,
                f"Safety Guard: File '{path}' exists but has not been read in this session. "
                "Read the file first to verify existing content before modifying.",
            )
        return True, None

    try:
        st = os.stat(norm_path)
    except OSError as e:
        return False, f"Safety Guard error stating file '{path}': {e}"

    obs_mtime_ns, obs_size, obs_truncated = entry
    if obs_truncated:
        return (
            False,
            f"Safety Guard: File '{path}' was only partially/truncatedly read in this session. "
            "Re-read the complete target content before modifying.",
        )
    if st.st_mtime_ns != obs_mtime_ns or st.st_size != obs_size:
        return (
            False,
            f"Safety Guard: File '{path}' was modified externally on disk since last read "
            f"(observed mtime_ns={obs_mtime_ns}, size={obs_size}; current mtime_ns={st.st_mtime_ns}, size={st.st_size}). "
            "Re-read the file to ensure changes are not overwritten.",
        )

    return True, None


def _normalize_fuzzy_text(text: str) -> str:
    """Normalize line endings, trailing whitespace per line, smart quotes and dashes."""
    text = text.replace("\r\n", "\n")
    text = text.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    text = text.replace("–", "-").replace("—", "-")
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines)


def _fuzzy_find_block(original_text: str, search_block: str) -> Tuple[Optional[Tuple[int, int]], str]:
    """
    Fuzzy match fallback normalizing line endings, trailing whitespace, and smart quotes/dashes.
    Preserves original line endings and returns (span, stage_name).
    """
    if not search_block:
        return None, "empty_search"

    match_span, stage = FuzzyMatcher.find_match(original_text, search_block)
    if match_span is not None:
        return match_span, stage

    norm_orig = _normalize_fuzzy_text(original_text)
    norm_search = _normalize_fuzzy_text(search_block)

    norm_idx = norm_orig.find(norm_search)
    if norm_idx != -1:
        orig_lines = original_text.splitlines(keepends=True)
        search_lines_count = len(norm_search.split("\n"))
        norm_line_idx = norm_orig[:norm_idx].count("\n")
        start_char = sum(len(l) for l in orig_lines[:norm_line_idx])
        end_char = sum(len(l) for l in orig_lines[: norm_line_idx + search_lines_count])
        return (start_char, end_char), "normalized_fuzzy"

    return None, "no_match"


def apply_search_replace(
    original_text: str,
    search_block: str,
    replace_block: str,
    file_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Applies exact or fuzzy search-replace to text and returns a unified diff snippet preview.
    Preserves original file line endings.
    """
    if not search_block:
        return {
            "success": False,
            "error": "Empty search block provided.",
            "patched_text": original_text,
            "diff_preview": "",
            "stage": "empty",
        }

    is_crlf = "\r\n" in original_text and "\n" not in original_text.replace("\r\n", "")
    target_replace = replace_block
    if is_crlf and "\r\n" not in target_replace:
        target_replace = target_replace.replace("\n", "\r\n")

    if search_block in original_text:
        patched = original_text.replace(search_block, target_replace, 1)
        stage = "exact"
        diff_lines = list(
            difflib.unified_diff(
                original_text.splitlines(keepends=True),
                patched.splitlines(keepends=True),
                fromfile=f"a/{file_path or 'file'}",
                tofile=f"b/{file_path or 'file'}",
                n=3,
            )
        )
        return {
            "success": True,
            "patched_text": patched,
            "diff_preview": "".join(diff_lines),
            "match_type": "exact",
            "stage": stage,
        }

    span, stage = _fuzzy_find_block(original_text, search_block)
    if span is not None:
        start, end = span
        patched = original_text[:start] + target_replace + original_text[end:]
        diff_lines = list(
            difflib.unified_diff(
                original_text.splitlines(keepends=True),
                patched.splitlines(keepends=True),
                fromfile=f"a/{file_path or 'file'}",
                tofile=f"b/{file_path or 'file'}",
                n=3,
            )
        )
        return {
            "success": True,
            "patched_text": patched,
            "diff_preview": "".join(diff_lines),
            "match_type": "fuzzy",
            "stage": stage,
        }

    return {
        "success": False,
        "error": "Search block could not be matched across exact or fuzzy stages.",
        "patched_text": original_text,
        "diff_preview": "",
        "stage": "no_match",
    }


class StaleOverwriteGuard:
    """
    Guards files against blind or out-of-order overwrites.
    """

    def __init__(self):
        self._read_records: Dict[str, FileReadRecord] = {}

    def record_read(self, path: str) -> None:
        """Records a successful read event for a file."""
        norm_path = os.path.normcase(os.path.abspath(str(path)))
        if os.path.exists(norm_path):
            mtime = os.path.getmtime(norm_path)
            try:
                with open(norm_path, "rb") as f:
                    file_hash = hashlib.sha256(f.read()).hexdigest()
            except Exception:
                file_hash = ""
            self._read_records[norm_path] = FileReadRecord(
                path=norm_path,
                mtime=mtime,
                sha256=file_hash,
                read_timestamp=os.path.getmtime(norm_path),
            )
            record_file_observation(norm_path)

    def verify_can_modify(self, path: str) -> Tuple[bool, Optional[str]]:
        """
        Verifies if a file is safe to modify or overwrite.
        Returns (True, None) if safe, or (False, error_reason) if unsafe.
        """
        try:
            from monika.core.security.terminal_guard import assert_safe_write_path

            assert_safe_write_path(path)
        except Exception as sec_exc:
            return False, f"Safety Guard: {sec_exc}"

        norm_path = os.path.normcase(os.path.abspath(str(path)))
        if not os.path.exists(norm_path):
            return True, None

        obs_ok, obs_reason = check_file_observation(norm_path, require_prior_read=True)
        if not obs_ok:
            return False, obs_reason

        record = self._read_records.get(norm_path)
        if record is None:
            return (
                False,
                f"Safety Guard: File '{path}' exists but has not been read in this session. "
                "Read the file first to verify existing content before modifying.",
            )

        current_mtime = os.path.getmtime(norm_path)
        if current_mtime > record.mtime + 0.001:
            try:
                with open(norm_path, "rb") as f:
                    current_hash = hashlib.sha256(f.read()).hexdigest()
                if current_hash != record.sha256:
                    return (
                        False,
                        f"Safety Guard: File '{path}' was modified externally on disk since last read. "
                        "Re-read the file to ensure changes are not overwritten.",
                    )
            except Exception as exc:
                return False, f"Safety Guard error checking file '{path}': {exc}"

        return True, None


def _lf_index_map(content: str) -> List[int]:
    """Map each index in `content.replace('\\r\\n', '\\n')` (plus sentinel len) back to `content`."""
    mapping: List[int] = []
    i = 0
    n = len(content)
    while i < n:
        if content[i] == "\r" and i + 1 < n and content[i + 1] == "\n":
            mapping.append(i)
            i += 2
        else:
            mapping.append(i)
            i += 1
    mapping.append(n)
    return mapping


_WIN32_REPLACE_BACKOFFS = (0.01, 0.025, 0.05, 0.1, 0.2)


def _replace_with_win32_backoff(src: str, dst: str) -> None:
    """Atomically replace `dst` with `src`, retrying transient Windows WinError 5 / 32 sharing locks."""
    import time

    for idx, delay in enumerate(_WIN32_REPLACE_BACKOFFS):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) and idx == len(_WIN32_REPLACE_BACKOFFS) - 1:
                raise
            time.sleep(delay)
        except OSError as exc:
            if getattr(exc, "winerror", None) in (5, 32) and idx < len(_WIN32_REPLACE_BACKOFFS) - 1:
                time.sleep(delay)
            else:
                raise
    os.replace(src, dst)


class FuzzyMatcher:
    """
    9-Stage progressive fuzzy matcher for resilient search-and-replace.
    """

    @classmethod
    def find_match(cls, content: str, target: str) -> Tuple[Optional[Tuple[int, int]], str]:
        """
        Attempts to find target in content across 9 stages.
        Returns ((start_idx, end_idx), stage_name) or (None, "no_match").
        """
        if not target:
            return None, "empty_target"

        idx = content.find(target)
        if idx != -1:
            return (idx, idx + len(target)), "exact"

        content_lf = content.replace("\r\n", "\n")
        target_lf = target.replace("\r\n", "\n")
        lf_map = _lf_index_map(content) if "\r\n" in content else None

        def _remap(span: Optional[Tuple[int, int]]) -> Optional[Tuple[int, int]]:
            if span is None or lf_map is None:
                return span
            s_lf, e_lf = span
            s_clamped = max(0, min(s_lf, len(lf_map) - 1))
            e_clamped = max(s_clamped, min(e_lf, len(lf_map) - 1))
            return lf_map[s_clamped], lf_map[e_clamped]

        idx_lf = content_lf.find(target_lf)
        if idx_lf != -1:
            return _remap((idx_lf, idx_lf + len(target_lf))), "exact_lf"

        content_lines = content_lf.splitlines(keepends=True)
        target_lines = target_lf.splitlines(keepends=True)

        match = cls._match_line_trimmed(content_lines, target_lines)
        if match:
            return _remap(match), "line_trimmed"

        match = cls._match_indentation_flexible(content_lines, target_lines)
        if match:
            return _remap(match), "indentation_flexible"

        match = cls._match_trimmed_boundary(content_lf, target_lf)
        if match:
            return _remap(match), "trimmed_boundary"

        match = cls._match_whitespace_normalized(content_lf, target_lf)
        if match:
            return _remap(match), "whitespace_normalized"

        match = cls._match_escape_normalized(content_lf, target_lf)
        if match:
            return _remap(match), "escape_normalized"

        match = cls._match_unicode_normalized(content_lf, target_lf)
        if match:
            return _remap(match), "unicode_normalized"

        match = cls._match_block_anchor(content_lines, target_lines)
        if match:
            return _remap(match), "block_anchor"

        match = cls._match_context_aware(content_lines, target_lines, threshold=0.80)
        if match:
            return _remap(match), "context_aware"

        return None, "no_match"

    @classmethod
    def _match_line_trimmed(cls, c_lines: List[str], t_lines: List[str]) -> Optional[Tuple[int, int]]:
        t_stripped = [l.rstrip() for l in t_lines]
        t_len = len(t_lines)
        for i in range(len(c_lines) - t_len + 1):
            window = [l.rstrip() for l in c_lines[i : i + t_len]]
            if window == t_stripped:
                start = sum(len(l) for l in c_lines[:i])
                length = sum(len(l) for l in c_lines[i : i + t_len])
                return start, start + length
        return None

    @classmethod
    def _match_whitespace_normalized(cls, content: str, target: str) -> Optional[Tuple[int, int]]:
        tokens = [re.escape(tok) for tok in target.split()]
        if not tokens:
            return None
        pattern = r"\s+".join(tokens)
        match = re.search(pattern, content)
        if match:
            return match.start(), match.end()
        return None

    @classmethod
    def _match_indentation_flexible(cls, c_lines: List[str], t_lines: List[str]) -> Optional[Tuple[int, int]]:
        t_dedent = [l.lstrip() for l in t_lines]
        t_len = len(t_lines)
        for i in range(len(c_lines) - t_len + 1):
            window = [l.lstrip() for l in c_lines[i : i + t_len]]
            if window == t_dedent:
                start = sum(len(l) for l in c_lines[:i])
                length = sum(len(l) for l in c_lines[i : i + t_len])
                return start, start + length
        return None

    @classmethod
    def _match_escape_normalized(cls, content: str, target: str) -> Optional[Tuple[int, int]]:
        return match_escape_normalized(content, target)

    @classmethod
    def _match_trimmed_boundary(cls, content: str, target: str) -> Optional[Tuple[int, int]]:
        return match_trimmed_boundary(content, target)

    @classmethod
    def _match_unicode_normalized(cls, content: str, target: str) -> Optional[Tuple[int, int]]:
        return match_unicode_normalized(content, target)

    @classmethod
    def _match_block_anchor(cls, c_lines: List[str], t_lines: List[str]) -> Optional[Tuple[int, int]]:
        return match_block_anchor(c_lines, t_lines)

    @classmethod
    def _match_context_aware(
        cls, c_lines: List[str], t_lines: List[str], threshold: float = 0.80
    ) -> Optional[Tuple[int, int]]:
        return match_context_aware(c_lines, t_lines, threshold=threshold)


class FilePatchEngine:
    """
    High-level facade orchestrating safe file reading, 9-stage fuzzy patching,
    and post-edit linting.
    """

    def __init__(self):
        self.guard = StaleOverwriteGuard()

    def read_file(self, path: str, offset: int = 1, limit: int = 2000, max_chars: int = 12000) -> Tuple[bool, str]:
        return engine_read_file(self, path, offset=offset, limit=limit, max_chars=max_chars)

    def write_file(self, path: str, content: str, allow_overwrite: bool = False) -> Tuple[bool, str]:
        return engine_write_file(self, path, content, allow_overwrite=allow_overwrite)

    def patch_file(self, path: str, old_string: str, new_string: str, replace_all: bool = False) -> Tuple[bool, str]:
        return engine_patch_file(self, path, old_string, new_string, replace_all=replace_all)

    @staticmethod
    def _resolve_op_path(raw_path: Optional[str], workspace_root: Optional[str]) -> str:
        return resolve_op_path(raw_path, workspace_root)

    def apply_multi_patch(
        self,
        patch_text: str,
        dry_run: bool = False,
        workspace_root: Optional[str] = None,
    ) -> Tuple[bool, str, List[Dict[str, Any]]]:
        return engine_apply_multi_patch(self, patch_text, dry_run=dry_run, workspace_root=workspace_root)


__all__ = [
    "FilePatchEngine",
    "FileReadRecord",
    "FuzzyMatcher",
    "PatchOperation",
    "StaleOverwriteGuard",
    "SyntaxLinter",
    "V4APatchParser",
    "apply_search_replace",
    "check_file_observation",
    "record_file_observation",
]
