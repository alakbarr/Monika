# ==============================================================================
# File: analysis/tools/_file_patch_applier.py
# ==============================================================================

"""
Internal applier, syntax linter, fuzzy matcher stage helpers, and V4A multi-file
patch parser for FilePatchEngine.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
import difflib
import json
import logging
import os
import re
import tempfile
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.Tools.FilePatchEngine")


def match_escape_normalized(content: str, target: str) -> Optional[Tuple[int, int]]:
    unescaped = target.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')
    idx = content.find(unescaped)
    if idx != -1:
        return idx, idx + len(unescaped)
    return None


def match_trimmed_boundary(content: str, target: str) -> Optional[Tuple[int, int]]:
    t_strip = target.strip()
    if not t_strip:
        return None
    idx = content.find(t_strip)
    if idx != -1:
        return idx, idx + len(t_strip)
    return None


def match_unicode_normalized(content: str, target: str) -> Optional[Tuple[int, int]]:
    c_nfkd = unicodedata.normalize("NFKD", content)
    t_nfkd = unicodedata.normalize("NFKD", target)
    idx = c_nfkd.find(t_nfkd)
    if idx != -1:
        return idx, idx + len(target)
    return None


def match_block_anchor(c_lines: List[str], t_lines: List[str]) -> Optional[Tuple[int, int]]:
    if len(t_lines) < 3:
        return None
    first_anchor = t_lines[0].strip()
    last_anchor = t_lines[-1].strip()
    t_len = len(t_lines)

    for i in range(len(c_lines) - t_len + 1):
        if c_lines[i].strip() == first_anchor:
            for j in range(max(0, i + t_len - 3), min(len(c_lines), i + t_len + 3)):
                if c_lines[j].strip() == last_anchor:
                    start = sum(len(l) for l in c_lines[:i])
                    length = sum(len(l) for l in c_lines[i : j + 1])
                    return start, start + length
    return None


def match_context_aware(c_lines: List[str], t_lines: List[str], threshold: float = 0.80) -> Optional[Tuple[int, int]]:
    t_len = len(t_lines)
    if t_len == 0 or len(c_lines) < t_len:
        return None

    t_text = "".join(t_lines)
    best_ratio = 0.0
    best_span = None

    for i in range(len(c_lines) - t_len + 1):
        window = "".join(c_lines[i : i + t_len])
        matcher = difflib.SequenceMatcher(None, window, t_text)
        ratio = matcher.ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            if ratio >= threshold:
                start = sum(len(l) for l in c_lines[:i])
                length = len(window)
                best_span = (start, start + length)

    return best_span


class SyntaxLinter:
    """
    In-process syntax linter for immediate post-edit diagnostic feedback.
    """

    @classmethod
    def lint_content(cls, path: str, content: str) -> Optional[str]:
        """
        Lints content based on file extension.
        Returns an error message string if syntax is invalid, or None if valid.
        """
        ext = os.path.splitext(path)[1].lower()

        if ext == ".py":
            try:
                ast.parse(content, filename=path)
            except SyntaxError as e:
                return f"Python SyntaxError at line {e.lineno}, col {e.offset}: {e.msg}\n  {e.text}"

        elif ext == ".json":
            try:
                json.loads(content)
            except Exception as e:
                return f"JSON ParseError: {e}"

        elif ext in (".yaml", ".yml"):
            try:
                import yaml

                yaml.safe_load(content)
            except Exception as e:
                return f"YAML ParseError: {e}"

        return None


def engine_read_file(
    engine: Any,
    path: str,
    offset: int = 1,
    limit: int = 2000,
    max_chars: int = 12000,
) -> Tuple[bool, str]:
    """Reads file content with 1-indexed line numbers, max_chars ceiling, and read-hash tracking."""
    import monika.application.analysis.tools.file_patch_engine as _fpe

    try:
        from monika.core.security.terminal_guard import assert_safe_read_path

        assert_safe_read_path(path)
    except Exception as sec_exc:
        return False, f"Safety Guard: {sec_exc}"

    norm_path = os.path.normpath(os.path.abspath(path))
    if not os.path.exists(norm_path):
        return False, f"File not found: '{path}'"

    try:
        with open(norm_path, "r", encoding="utf-8", errors="replace", newline="") as f:
            lines = f.readlines()

        start = max(0, offset - 1)
        end = min(len(lines), start + limit)
        selected_lines = lines[start:end]

        header = f"[Viewing '{path}' - lines {start + 1} to {end} of {len(lines)}]\n"
        eff_max_chars = max(200, int(max_chars)) if max_chars else 12000
        parts: List[str] = [header]
        total_len = len(header)
        last_included_line = start
        truncated = False
        for i, line in enumerate(selected_lines, start=start):
            formatted = f"{i + 1:6d}: {line}"
            if total_len + len(formatted) > eff_max_chars and last_included_line > start:
                truncated = True
                break
            parts.append(formatted)
            total_len += len(formatted)
            last_included_line = i + 1

        if not truncated:
            engine.guard.record_read(norm_path)
        _fpe.record_file_observation(norm_path, truncated=truncated)

        if truncated:
            parts.append(
                f"\n... [TRUNCATED at {eff_max_chars} chars (line {last_included_line} of {len(lines)}). "
                f"Use search_system_docs / search_files or read_file(path=..., offset={last_included_line + 1}, limit=...) "
                "to inspect further.]"
            )
        return True, "".join(parts)
    except Exception as exc:
        return False, f"Error reading file '{path}': {exc}"


def engine_write_file(engine: Any, path: str, content: str, allow_overwrite: bool = False) -> Tuple[bool, str]:
    """Safely writes full file content under stale-overwrite and large-file wipeout protection."""
    import monika.application.analysis.tools.file_patch_engine as _fpe

    if not content.strip():
        return False, "Safety Guard: Writing an empty file (0 bytes) is prohibited."

    norm_path = os.path.normpath(os.path.abspath(path))
    with _fpe._get_file_lock(norm_path):
        can_mod, reason = engine.guard.verify_can_modify(path)
        if not can_mod:
            return False, reason or "Write rejected by safety guard."

        if os.path.exists(norm_path) and not allow_overwrite:
            try:
                with open(norm_path, "r", encoding="utf-8", errors="replace") as f:
                    existing_lines = sum(1 for _ in f)
                if existing_lines > 100:
                    return (
                        False,
                        f"Safety Guard: Existing file '{path}' is large ({existing_lines} lines). "
                        "To prevent accidental truncation or loss of codebase context, please use 'patch' "
                        "for targeted edits, or explicitly pass allow_overwrite=True if replacing the entire file.",
                    )
            except Exception as exc:
                logger.debug("Overwrite size precheck skipped: %s", exc)

        lint_err = _fpe.SyntaxLinter.lint_content(path, content)
        if lint_err:
            return False, f"Write rejected due to syntax error:\n{lint_err}"

        os.makedirs(os.path.dirname(norm_path), exist_ok=True)

        try:
            with open(norm_path, "w", encoding="utf-8", newline="") as f:
                f.write(content)
            engine.guard.record_read(norm_path)
            _fpe.record_file_observation(norm_path)
            return True, f"Successfully wrote {len(content)} characters to '{path}'"
        except Exception as exc:
            return False, f"Failed writing to '{path}': {exc}"


def _find_substring_line_numbers(content: str, needle: str, *, limit: int = 5) -> List[int]:
    lines: List[int] = []
    start = 0
    while len(lines) <= limit:
        idx = content.find(needle, start)
        if idx == -1:
            break
        lines.append(content[:idx].count("\n") + 1)
        start = idx + max(1, len(needle))
    return lines


def _check_ambiguous_target(original_content: str, old_string: str, path: str) -> Optional[str]:
    """Return an explicit fail-closed message when `old_string` matches multiple locations."""
    candidates = [(original_content, old_string)]
    if "\r\n" in original_content:
        candidates.append((original_content.replace("\r\n", "\n"), old_string.replace("\r\n", "\n")))
    for haystack, needle in candidates:
        lines = _find_substring_line_numbers(haystack, needle)
        if len(lines) > 1:
            preview = ", ".join(str(ln) for ln in lines[:5])
            return (
                f"Patch rejected: ambiguous target string matched {len(lines)} locations in '{path}' "
                f"(lines {preview}). Include more surrounding context or pass replace_all=True."
            )
    return None


def _replace_all_matched_spans(
    original_content: str,
    old_string: str,
    eff_new: str,
    *,
    fuzzy_finder: Any,
) -> Tuple[str, int]:
    """Replace all exact, CRLF-normalized, or fuzzy occurrences while preserving target spans."""
    if old_string in original_content:
        return original_content.replace(old_string, eff_new), original_content.count(old_string)

    orig_lf = original_content.replace("\r\n", "\n")
    old_lf = old_string.replace("\r\n", "\n")
    if "\r\n" in original_content and old_lf in orig_lf:
        import monika.application.analysis.tools.file_patch_engine as _fpe

        lf_map = _fpe._lf_index_map(original_content)
        parts: List[str] = []
        cursor_orig = 0
        cursor_lf = 0
        hits = 0
        while True:
            idx_lf = orig_lf.find(old_lf, cursor_lf)
            if idx_lf == -1:
                break
            end_lf = idx_lf + len(old_lf)
            s_orig = lf_map[idx_lf]
            e_orig = lf_map[end_lf]
            parts.append(original_content[cursor_orig:s_orig])
            parts.append(eff_new)
            cursor_orig = e_orig
            cursor_lf = end_lf
            hits += 1
        parts.append(original_content[cursor_orig:])
        return "".join(parts), hits

    parts = []
    cursor = 0
    hits = 0
    while cursor < len(original_content):
        span, _ = fuzzy_finder(original_content[cursor:], old_string)
        if span is None or span[1] <= span[0]:
            break
        s, e = cursor + span[0], cursor + span[1]
        parts.append(original_content[cursor:s])
        parts.append(eff_new)
        cursor = e
        hits += 1
    parts.append(original_content[cursor:])
    return "".join(parts), hits


def engine_patch_file(
    engine: Any, path: str, old_string: str, new_string: str, replace_all: bool = False
) -> Tuple[bool, str]:
    """Applies a targeted find-and-replace using 9-stage fuzzy matching."""
    import monika.application.analysis.tools.file_patch_engine as _fpe

    norm_path = os.path.normpath(os.path.abspath(path))
    with _fpe._get_file_lock(norm_path):
        can_mod, reason = engine.guard.verify_can_modify(path)
        if not can_mod:
            return False, reason or "Patch rejected by safety guard."

        if not os.path.exists(norm_path):
            return False, f"File not found: '{path}'"

        try:
            with open(norm_path, "r", encoding="utf-8", errors="replace", newline="") as f:
                original_content = f.read()

            match_span, stage = _fpe.FuzzyMatcher.find_match(original_content, old_string)
            if match_span is None:
                return (
                    False,
                    f"Patch failed: target string not found in '{path}' across all 9 fuzzy matching stages.",
                )

            if not replace_all:
                ambig_err = _check_ambiguous_target(original_content, old_string, path)
                if ambig_err is not None:
                    return False, ambig_err

            start, end = match_span
            eff_new = new_string
            if "\r\n" in original_content and "\n" in eff_new:
                eff_new = eff_new.replace("\r\n", "\n").replace("\n", "\r\n")
            if replace_all:
                patched_content, replaced_hits = _replace_all_matched_spans(
                    original_content,
                    old_string,
                    eff_new,
                    fuzzy_finder=_fpe.FuzzyMatcher.find_match,
                )
                if replaced_hits == 0 or patched_content == original_content:
                    return (
                        False,
                        f"Patch failed: replace_all found 0 replaceable spans in '{path}'.",
                    )
            else:
                patched_content = original_content[:start] + eff_new + original_content[end:]

            lint_err = _fpe.SyntaxLinter.lint_content(path, patched_content)
            if lint_err:
                return (
                    False,
                    f"Patch resulted in syntax error (stage matched: {stage}). Aborting write:\n{lint_err}",
                )

            with open(norm_path, "w", encoding="utf-8", newline="") as f:
                f.write(patched_content)

            engine.guard.record_read(norm_path)
            _fpe.record_file_observation(norm_path)
            return (
                True,
                f"Successfully patched '{path}' (matched via stage: {stage}). Replaced {end - start} chars.",
            )
        except Exception as exc:
            return False, f"Error patching '{path}': {exc}"


def resolve_op_path(raw_path: Optional[str], workspace_root: Optional[str]) -> str:
    """Resolve patch operation path against workspace_root when relative, falling back to CWD."""
    if not raw_path:
        return ""
    cleaned = str(raw_path).strip()
    if not cleaned:
        return ""
    if workspace_root and not os.path.isabs(cleaned):
        return os.path.normpath(os.path.abspath(os.path.join(workspace_root, cleaned)))
    return os.path.normpath(os.path.abspath(cleaned))


def engine_apply_multi_patch(
    engine: Any,
    patch_text: str,
    dry_run: bool = False,
    workspace_root: Optional[str] = None,
) -> Tuple[bool, str, List[Dict[str, Any]]]:
    """
    Two-phase transactional multi-file patch execution.
    Phase 1: In-memory simulation and full AST / syntax lint verification.
    Phase 2: Atomic disk commit if and only if Phase 1 passes 100%.
    """
    import monika.application.analysis.tools.file_patch_engine as _fpe

    ops = _fpe.V4APatchParser.parse(patch_text)
    if not ops:
        return False, "No valid patch operations found in patch text.", []

    staged_contents: Dict[str, str] = {}
    staged_deletions: List[str] = []
    staged_moves: List[Tuple[str, str]] = []
    op_summaries: List[Dict[str, Any]] = []

    for idx, op in enumerate(ops):
        norm_path = engine._resolve_op_path(op.path, workspace_root)

        if op.action == "UPDATE":
            if not norm_path:
                return False, "Phase 1 Dry-run failed: UPDATE missing target file path.", op_summaries

            can_mod, reason = engine.guard.verify_can_modify(norm_path)
            if not can_mod:
                return False, f"Phase 1 Dry-run rejected for '{op.path}': {reason}", op_summaries

            if norm_path in staged_contents:
                current_content = staged_contents[norm_path]
            else:
                if not os.path.exists(norm_path):
                    return False, f"Phase 1 Dry-run failed: file '{op.path}' does not exist on disk.", op_summaries
                try:
                    with open(norm_path, "r", encoding="utf-8", errors="replace") as f:
                        current_content = f.read()
                except Exception as e:
                    return False, f"Phase 1 Dry-run failed reading '{op.path}': {e}", op_summaries

            if op.search_content:
                match_span, stage = _fpe.FuzzyMatcher.find_match(current_content, op.search_content)
                if match_span is None:
                    return (
                        False,
                        f"Phase 1 Dry-run failed: search block #{idx + 1} not found in '{op.path}' across 9 fuzzy stages.",
                        op_summaries,
                    )
                start, end = match_span
                new_content = current_content[:start] + (op.replace_content or "") + current_content[end:]
            else:
                new_content = op.replace_content or ""
                stage = "full_replace"

            lint_err = _fpe.SyntaxLinter.lint_content(norm_path, new_content)
            if lint_err:
                return (
                    False,
                    f"Phase 1 Dry-run failed: syntax error in '{op.path}' after applying patch #{idx + 1}:\n{lint_err}",
                    op_summaries,
                )

            staged_contents[norm_path] = new_content
            op_summaries.append(
                {
                    "action": "UPDATE",
                    "path": op.path,
                    "stage": stage,
                    "length": len(new_content),
                }
            )

        elif op.action == "ADD":
            if not norm_path:
                return False, "Phase 1 Dry-run failed: ADD missing target file path.", op_summaries
            can_mod, reason = engine.guard.verify_can_modify(norm_path)
            if not can_mod:
                return False, f"Phase 1 Dry-run rejected ADD for '{op.path}': {reason}", op_summaries
            new_content = op.new_file_content or ""
            lint_err = _fpe.SyntaxLinter.lint_content(norm_path, new_content)
            if lint_err:
                return (
                    False,
                    f"Phase 1 Dry-run failed: syntax error in new file '{op.path}':\n{lint_err}",
                    op_summaries,
                )
            staged_contents[norm_path] = new_content
            op_summaries.append(
                {
                    "action": "ADD",
                    "path": op.path,
                    "length": len(new_content),
                }
            )

        elif op.action == "DELETE":
            if not norm_path or not os.path.exists(norm_path):
                return False, f"Phase 1 Dry-run failed: file to delete '{op.path}' does not exist.", op_summaries
            can_mod, reason = engine.guard.verify_can_modify(norm_path)
            if not can_mod:
                return False, f"Phase 1 Dry-run rejected DELETE for '{op.path}': {reason}", op_summaries
            staged_deletions.append(norm_path)
            op_summaries.append({"action": "DELETE", "path": op.path})

        elif op.action == "MOVE":
            if not norm_path or not op.new_path:
                return (
                    False,
                    f"Phase 1 Dry-run failed: MOVE operation missing target path for '{op.path}'.",
                    op_summaries,
                )
            can_mod_src, reason_src = engine.guard.verify_can_modify(norm_path)
            if not can_mod_src:
                return False, f"Phase 1 Dry-run rejected MOVE source '{op.path}': {reason_src}", op_summaries
            norm_new_path = engine._resolve_op_path(op.new_path, workspace_root)
            can_mod_dst, reason_dst = engine.guard.verify_can_modify(norm_new_path)
            if not can_mod_dst:
                return False, f"Phase 1 Dry-run rejected MOVE target '{op.new_path}': {reason_dst}", op_summaries
            if not os.path.exists(norm_path):
                return False, f"Phase 1 Dry-run failed: file to move '{op.path}' does not exist.", op_summaries
            staged_moves.append((norm_path, norm_new_path))
            op_summaries.append({"action": "MOVE", "path": op.path, "new_path": op.new_path})

    if dry_run:
        return True, f"Dry-run passed: all {len(ops)} operations verified with zero syntax errors.", op_summaries

    backups: Dict[str, Optional[bytes]] = {}
    touched_paths: List[str] = (
        list(staged_contents.keys())
        + [src for src, _ in staged_moves]
        + [dst for _, dst in staged_moves]
        + list(staged_deletions)
    )
    for p in touched_paths:
        if p not in backups:
            if os.path.exists(p):
                with open(p, "rb") as bf:
                    backups[p] = bf.read()
            else:
                backups[p] = None

    try:
        for file_path, content in staged_contents.items():
            parent = os.path.dirname(file_path) or "."
            os.makedirs(parent, exist_ok=True)
            orig_bytes = backups.get(file_path)
            normalized_out = content.replace("\r\n", "\n")
            if orig_bytes is not None and b"\r\n" in orig_bytes:
                normalized_out = normalized_out.replace("\n", "\r\n")
            fd, tmp_name = tempfile.mkstemp(dir=parent, prefix=".patch_", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                    f.write(normalized_out)
                    f.flush()
                    os.fsync(f.fileno())
                try:
                    os.chmod(tmp_name, 0o600)
                except OSError as exc:
                    logger.debug("chmod 0o600 skipped on temp patch file %s: %s", tmp_name, exc)
                _fpe._replace_with_win32_backoff(tmp_name, file_path)
            except Exception:
                if os.path.exists(tmp_name):
                    os.remove(tmp_name)
                raise
            engine.guard.record_read(file_path)

        for src, dst in staged_moves:
            os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
            os.replace(src, dst)
            engine.guard.record_read(dst)

        for del_path in staged_deletions:
            if os.path.exists(del_path):
                os.remove(del_path)

        return (
            True,
            f"Successfully committed {len(ops)} operations across {len(staged_contents)} files.",
            op_summaries,
        )
    except Exception as exc:
        for path_key, orig_data in backups.items():
            try:
                if orig_data is None:
                    if os.path.exists(path_key):
                        os.remove(path_key)
                else:
                    os.makedirs(os.path.dirname(path_key) or ".", exist_ok=True)
                    with open(path_key, "wb") as rf:
                        rf.write(orig_data)
            except Exception as rollback_exc:
                logger.debug("Rollback restore failed for %s: %s", path_key, rollback_exc)
        return False, f"Phase 2 Commit failed during disk write (rolled back): {exc}", op_summaries


@dataclass
class PatchOperation:
    action: str  # "UPDATE", "ADD", "DELETE", "MOVE"
    path: str
    new_path: Optional[str] = None
    search_content: Optional[str] = None
    replace_content: Optional[str] = None
    new_file_content: Optional[str] = None


class V4APatchParser:
    """
    Parses unified multi-file patches with syntax:
    *** Update File: path/to/file ***
    *** Add File: path/to/file ***
    *** Delete File: path/to/file ***
    *** Move File: old/path -> new/path ***
    """

    FILE_HEADER_RE = re.compile(
        r"^\*{3}\s+(Update File|Add File|Delete File|Move File):\s*(.+?)\s*\*{3}$",
        re.MULTILINE,
    )

    SEARCH_REPLACE_RE = re.compile(
        r"<<<<<<<\s*SEARCH\r?\n(.*?)\r?\n=======\r?\n(.*?)\r?\n>>>>>>>\s*REPLACE",
        re.DOTALL,
    )

    @classmethod
    def parse(cls, patch_text: str) -> List[PatchOperation]:
        operations: List[PatchOperation] = []
        if not patch_text or not patch_text.strip():
            return operations

        matches = list(cls.FILE_HEADER_RE.finditer(patch_text))
        if not matches:
            sr_match = cls.SEARCH_REPLACE_RE.search(patch_text)
            if sr_match:
                operations.append(
                    PatchOperation(
                        action="UPDATE",
                        path="",
                        search_content=sr_match.group(1),
                        replace_content=sr_match.group(2),
                    )
                )
            return operations

        for i, m in enumerate(matches):
            action_type = m.group(1).upper()
            target_info = m.group(2).strip()
            start_body = m.end()
            end_body = matches[i + 1].start() if i + 1 < len(matches) else len(patch_text)
            body = patch_text[start_body:end_body].strip()

            if "UPDATE FILE" in action_type:
                sr_blocks = list(cls.SEARCH_REPLACE_RE.finditer(body))
                if sr_blocks:
                    for sr in sr_blocks:
                        operations.append(
                            PatchOperation(
                                action="UPDATE",
                                path=target_info,
                                search_content=sr.group(1),
                                replace_content=sr.group(2),
                            )
                        )
                else:
                    operations.append(
                        PatchOperation(
                            action="UPDATE",
                            path=target_info,
                            search_content="",
                            replace_content=body,
                        )
                    )
            elif "ADD FILE" in action_type:
                content_m = re.search(r"<<<<<<<\s*CONTENT\r?\n(.*?)\r?\n>>>>>>>\s*CONTENT", body, re.DOTALL)
                file_content = content_m.group(1) if content_m else body
                operations.append(
                    PatchOperation(
                        action="ADD",
                        path=target_info,
                        new_file_content=file_content,
                    )
                )
            elif "DELETE FILE" in action_type:
                operations.append(
                    PatchOperation(
                        action="DELETE",
                        path=target_info,
                    )
                )
            else:
                parts = [p.strip() for p in target_info.split("->")]
                if len(parts) == 2:
                    operations.append(
                        PatchOperation(
                            action="MOVE",
                            path=parts[0],
                            new_path=parts[1],
                        )
                    )

        return operations
