"""
File: analysis/tools/domain/spill_reader_tool.py
Domain tool handler allowing the AI agent to read back spilled context or observations
from PostgreSQL context_spill_blobs or disk spill cache on demand.
"""

import asyncio
import logging
import os
import pathlib
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, model_validator

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.security.log_redactor import redact_sensitive_text
from monika.core.security.nt_guard import is_dangerous_nt_namespace
from monika.core.security.terminal_guard import is_secret_credential_file
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort

logger = logging.getLogger("TradingAgent.Tools.SpillReader")


def _store() -> ToolTradeIntelStorePort:
    from monika.core.container import resolve_port

    return resolve_port("tool_trade_intel_store", ToolTradeIntelStorePort)


class RetrieveSpilledContextInput(BaseModel):
    """Input schema for retrieve_spilled_context tool."""

    blob_id: Optional[str] = Field(
        default=None,
        description="The pointer, ID, or file path of the spilled blob (e.g. 'spill_a1b2c3d4e5f6', 'db://spill/spill_a1b2c3d4e5f6', or 'data/tool_spill/foo.json').",
    )
    storage_key: Optional[str] = Field(
        default=None,
        description="Backward-compatible alias for blob_id.",
    )
    file_path: Optional[str] = Field(
        default=None,
        description="Direct file path of the spilled output on disk (alias for blob_id).",
    )
    filepath: Optional[str] = Field(
        default=None,
        description="Direct file path of the spilled output on disk (alias for blob_id).",
    )
    path: Optional[str] = Field(
        default=None,
        description="Direct file path of the spilled output on disk (alias for blob_id).",
    )
    full_output_file: Optional[str] = Field(
        default=None,
        description="Full output file path from spill notice (alias for blob_id).",
    )
    offset: int = Field(0, ge=0, description="Character offset to start reading from for pagination.")
    max_chars: int = Field(4000, ge=100, le=15000, description="Maximum number of characters to retrieve in one call.")
    grep_pattern: Optional[str] = Field(
        default=None,
        description="Optional regex or substring pattern to search lines within the spilled content (or across active session blobs when blob_id is omitted).",
    )
    line_offset: Optional[int] = Field(
        default=None,
        ge=0,
        description="Optional starting line index (0-based) for line pagination.",
    )
    line_limit: Optional[int] = Field(
        default=None,
        ge=1,
        le=500,
        description="Optional maximum number of lines to retrieve when using line pagination (1-500).",
    )
    limit: Optional[int] = Field(
        default=None,
        ge=1,
        description="Generic pagination limit alias (maps to line_limit if <= 500 or max_chars if > 500).",
    )

    @model_validator(mode="before")
    @classmethod
    def validate_id_present(cls, data: Any) -> Any:
        if isinstance(data, dict):
            raw_id = (
                data.get("blob_id")
                or data.get("file_path")
                or data.get("filepath")
                or data.get("path")
                or data.get("storage_key")
                or data.get("full_output_file")
            )
            raw_grep = str(data.get("grep_pattern") or "").strip()
            if not raw_id and not raw_grep:
                raise ValueError("Either 'blob_id', 'storage_key', 'file_path', or 'grep_pattern' must be provided.")
            if "limit" in data and data.get("limit") is not None:
                try:
                    lim = int(data["limit"])
                    if lim <= 500 and data.get("line_limit") is None:
                        data["line_limit"] = lim
                    elif lim > 500 and data.get("max_chars") is None:
                        data["max_chars"] = min(15000, lim)
                except (ValueError, TypeError) as exc:
                    logger.debug("Ignoring non-integer spill limit validator input: %s", exc)
        return data


def _resolve_default_spill_dir() -> Optional[Path]:
    """Resolve canonical SpillStore default dir without violating Application layer boundaries."""
    try:
        from monika.core.container import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        getter = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).get_spill_store_symbol(
            "get_default_spill_dir"
        )
        resolved = getter() if callable(getter) else None
        if isinstance(resolved, pathlib.Path):
            return resolved
    except Exception as port_err:
        logger.debug("[SpillReader] AgentRuntimeOpsPort unavailable for default spill dir: %s", port_err)

    if (
        sys.platform == "win32"
        and not os.environ.get("MONIKA_DATA_DIR")
        and not os.environ.get("MONIKA_HOME")
        and (local_app_data := os.environ.get("LOCALAPPDATA", "").strip())
    ):
        return pathlib.Path(local_app_data) / "monika" / "spill"
    return None


def _spill_search_dirs() -> List[Path]:
    from monika.core.paths import DATA_DIR, _is_isolated_runtime, get_data_dir

    data_root = get_data_dir()
    dirs = [
        data_root / "spill",
        data_root / "cache" / "spillover",
        data_root / "tool_spill",
        data_root / "tool_results",
        data_root / "compaction_spill",
    ]
    default_spill_dir = _resolve_default_spill_dir()
    if default_spill_dir is not None and default_spill_dir not in dirs:
        dirs.append(default_spill_dir)
    if not _is_isolated_runtime():
        if data_root != DATA_DIR:
            dirs.extend(
                [
                    DATA_DIR / "spill",
                    DATA_DIR / "cache" / "spillover",
                    DATA_DIR / "tool_spill",
                    DATA_DIR / "tool_results",
                    DATA_DIR / "compaction_spill",
                ]
            )
        dirs.extend(
            [
                Path("data/spill"),
                Path("data/cache/spillover"),
                Path("data/tool_spill"),
                Path("data/tool_results"),
                Path("data/compaction_spill"),
            ]
        )
    return dirs


def _has_unsafe_path_syntax(raw_path: str) -> bool:
    """Reject NT-namespace tricks, NTFS ADS streams, and credential filename aliases."""
    if not raw_path or is_dangerous_nt_namespace(raw_path):
        return True
    no_drive = raw_path[2:] if len(raw_path) >= 2 and raw_path[1] == ":" and raw_path[0].isalpha() else raw_path
    if ":" in no_drive:
        return True
    for seg in re.split(r"[\\/]+", no_drive):
        cleaned = seg.rstrip(". ")
        if cleaned and is_secret_credential_file(cleaned):
            return True
    return False


_SPILL_TEMP_FILENAME_RE = re.compile(
    r"^(?:spill_[a-zA-Z0-9_.\-]+|[a-z][a-z0-9_]*_[0-9a-f]{4,64})\.(?:json|txt)$",
    re.IGNORECASE,
)


def _is_allowed_spill_file(p_obj: Path, *, executor: Optional[Any] = None) -> bool:
    """Verify candidate path resolves strictly inside spill directories, active executor blobs, or hash-addressed temp spill artifacts."""
    if _has_unsafe_path_syntax(str(p_obj)):
        return False
    try:
        resolved = p_obj.resolve()
    except OSError:
        return False
    if p_obj.is_symlink() or is_secret_credential_file(resolved.name.rstrip(". ")):
        return False
    for sdir in _spill_search_dirs():
        try:
            dir_res = sdir.resolve()
            if resolved == dir_res or resolved.is_relative_to(dir_res):
                return True
        except OSError:
            continue
    import tempfile

    try:
        temp_root = Path(tempfile.gettempdir()).resolve()
        if resolved.is_relative_to(temp_root) and _SPILL_TEMP_FILENAME_RE.match(resolved.name):
            return True
    except OSError as temp_err:
        logger.debug(f"[SpillReader] Temp dir check skipped: {temp_err}")
    list_fn = getattr(executor, "list_spilled_blobs", None) if executor is not None else None
    if callable(list_fn):
        raw_entries = list_fn()
        if isinstance(raw_entries, (list, tuple, set)):
            for entry in raw_entries:
                if isinstance(entry, dict):
                    cand = str(entry.get("file_path") or entry.get("blob_id") or "").strip()
                    if cand:
                        try:
                            if resolved == Path(cand).resolve():
                                return True
                        except OSError, ValueError:
                            continue
    return False


def _iter_spill_files(pdir: Path) -> List[Path]:
    """Collect regular non-symlink, non-credential files in pdir and depth-1 session-* subdirs."""
    if not pdir.exists():
        return []
    files: List[Path] = []
    for entry in pdir.iterdir():
        if entry.is_symlink():
            continue
        if entry.is_file():
            if not is_secret_credential_file(entry.name):
                files.append(entry)
        elif entry.is_dir() and entry.name.startswith("session-"):
            for sub_entry in entry.iterdir():
                if sub_entry.is_file() and not sub_entry.is_symlink() and not is_secret_credential_file(sub_entry.name):
                    files.append(sub_entry)
    return files


async def _load_spilled_content(
    clean_id: str,
    *,
    effective_session: Optional[Any],
    executor: Optional[Any] = None,
) -> tuple[Optional[str], str]:
    """Load spilled content strictly from PostgreSQL or confined disk spill caches."""
    if _has_unsafe_path_syntax(clean_id):
        logger.warning(f"[SpillReader] Blocked unsafe spill identifier: {clean_id!r}")
        return None, "blocked"

    content: Optional[str] = None
    source = "unknown"

    if effective_session is not None:
        try:
            content = await _store().get_spilled_blob_payload(tx=effective_session, blob_id=clean_id)
            if content is not None:
                source = "postgres"
        except Exception as db_err:
            logger.debug(f"[SpillReader] PostgreSQL lookup failed for {clean_id}: {db_err}")

    if content is None:
        name_id = os.path.basename(clean_id)
        stem_id = os.path.splitext(name_id)[0]
        p_obj = Path(clean_id)

        if await asyncio.to_thread(lambda p=p_obj: p.exists() and p.is_file()):
            if not _is_allowed_spill_file(p_obj, executor=executor):
                logger.warning(f"[SpillReader] Denied arbitrary file read outside spill dirs: {clean_id!r}")
                return None, "blocked"
            try:
                content = await asyncio.to_thread(p_obj.read_text, encoding="utf-8", errors="replace")
                source = f"disk:{name_id}"
            except Exception as disk_err:
                logger.debug(f"[SpillReader] Direct disk read failed for {p_obj}: {disk_err}")

        if content is None:
            for pdir in _spill_search_dirs():
                for f in _iter_spill_files(pdir):
                    if (
                        clean_id in f.name
                        or name_id in f.name
                        or stem_id in f.name
                        or f.name == clean_id
                        or f.name == name_id
                        or f.stem == stem_id
                    ):
                        try:
                            content = await asyncio.to_thread(f.read_text, encoding="utf-8", errors="replace")
                            source = f"disk:{f.name}"
                            break
                        except Exception as disk_err:
                            logger.debug(f"[SpillReader] Disk read failed for {f}: {disk_err}")
                if content is not None:
                    break

    if content is not None:
        content = redact_sensitive_text(content)
    return content, source


def _compile_grep_regex(pattern_str: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern_str, re.IGNORECASE)
    except re.error:
        return re.compile(re.escape(pattern_str), re.IGNORECASE)


def _grep_content_lines(content: str, regex: re.Pattern[str]) -> tuple[str, int, int]:
    all_lines = content.splitlines()
    matching_line_indices = [i for i, line in enumerate(all_lines) if regex.search(line)]
    if not matching_line_indices:
        return "", 0, len(all_lines)

    included_lines: Dict[int, str] = {}
    for idx in matching_line_indices:
        start_i = max(0, idx - 2)
        end_i = min(len(all_lines), idx + 3)
        for ci in range(start_i, end_i):
            included_lines[ci] = all_lines[ci]

    formatted_blocks: List[str] = []
    for line_idx in sorted(included_lines.keys()):
        marker = ">" if line_idx in matching_line_indices else " "
        formatted_blocks.append(f"{marker} {line_idx + 1:5d} | {included_lines[line_idx]}")

    return "\n".join(formatted_blocks), len(matching_line_indices), len(all_lines)


def _collect_session_spill_candidates(executor: Optional[Any], *, max_candidates: int = 5) -> List[Dict[str, str]]:
    """Collect known spilled blobs from the active executor, falling back to recent disk spill files."""
    list_fn = getattr(executor, "list_spilled_blobs", None) if executor is not None else None
    if callable(list_fn):
        recorded = list_fn()
        if isinstance(recorded, list) and recorded:
            return [dict(item) for item in recorded[:max_candidates] if isinstance(item, dict) and item.get("blob_id")]

    recent_files: List[tuple[float, str]] = []
    cutoff = time.time() - 900.0
    from monika.core.paths import get_data_dir

    data_root = get_data_dir()
    for pdir in (data_root / "tool_spill", data_root / "cache" / "spillover", data_root / "spill"):
        for f in _iter_spill_files(pdir):
            try:
                mtime = f.stat().st_mtime
                if mtime >= cutoff:
                    recent_files.append((mtime, str(f)))
            except OSError:
                continue
    recent_files.sort(key=lambda item: item[0], reverse=True)
    return [{"blob_id": path_str, "tool_name": ""} for _, path_str in recent_files[:max_candidates]]


async def _grep_across_session_blobs(
    *,
    pattern_str: str,
    max_chars: int,
    effective_session: Optional[Any],
    executor: Optional[Any],
) -> Dict[str, Any]:
    candidates = _collect_session_spill_candidates(executor)
    if not candidates:
        return {
            "success": False,
            "grep_pattern": pattern_str,
            "searched_blobs": [],
            "available_blob_ids": [],
            "error": (
                "No spilled blobs are available in the current session to search. "
                "Call the specific macro/market tool directly if you need a metric."
            ),
        }

    regex = _compile_grep_regex(pattern_str)
    searched_blobs: List[str] = []
    matched_blobs: List[str] = []
    total_matches = 0
    sections: List[str] = []
    used_chars = 0

    for cand in candidates:
        cand_id = str(cand.get("blob_id") or "").replace("db://spill/", "").strip()
        if not cand_id:
            continue
        tool_label = str(cand.get("tool_name") or "").strip()
        content, _ = await _load_spilled_content(cand_id, effective_session=effective_session)
        if content is None:
            continue
        searched_blobs.append(cand_id)
        matched_text, match_count, _ = _grep_content_lines(content, regex)
        if match_count > 0:
            matched_blobs.append(cand_id)
            total_matches += match_count
            header = f"=== [{cand_id}{f' | {tool_label}' if tool_label else ''}] ({match_count} matches) ==="
            block = f"{header}\n{matched_text}"
            if used_chars < max_chars:
                remaining = max_chars - used_chars
                sections.append(block[:remaining])
                used_chars += len(block[:remaining]) + 2

    if not searched_blobs:
        return {
            "success": False,
            "grep_pattern": pattern_str,
            "searched_blobs": [],
            "available_blob_ids": candidates,
            "error": "No readable spilled blobs were found in database or disk caches for this session.",
        }

    res: Dict[str, Any] = {
        "success": True,
        "grep_pattern": pattern_str,
        "searched_blobs": searched_blobs,
        "matched_blobs": matched_blobs,
        "match_count": total_matches,
        "content": "\n\n".join(sections),
    }
    if total_matches == 0:
        res["note"] = (
            f"Pattern '{pattern_str}' was not found in {len(searched_blobs)} spilled blob(s). "
            "Use dedicated metric tools (e.g. get_macro_rates, get_treasury_yields) or pass a specific blob_id."
        )
    return res


async def handle_retrieve_spilled_context(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs: Any
) -> Dict[str, Any]:
    """
    Retrieves spilled content from PostgreSQL or disk spill caches.
    """
    raw_blob_id = str(
        args.get("blob_id")
        or args.get("file_path")
        or args.get("filepath")
        or args.get("path")
        or args.get("storage_key")
        or args.get("full_output_file")
        or ""
    ).strip()
    grep_pattern = args.get("grep_pattern")
    max_chars = min(15000, max(100, int(args.get("max_chars", 4000) or 4000)))
    effective_session = session or getattr(executor, "session", None)

    if not raw_blob_id:
        if grep_pattern and str(grep_pattern).strip():
            return await _grep_across_session_blobs(
                pattern_str=str(grep_pattern).strip(),
                max_chars=max_chars,
                effective_session=effective_session,
                executor=executor,
            )
        list_fn = getattr(executor, "list_spilled_blobs", None) if executor is not None else None
        avail = list_fn() if callable(list_fn) else []
        return {
            "success": False,
            "error": "Missing required argument 'blob_id' (or provide 'grep_pattern' to search active spilled blobs).",
            "available_blob_ids": avail,
        }

    clean_id = raw_blob_id.replace("db://spill/", "").strip()
    offset = max(0, int(args.get("offset", 0) or 0))
    line_offset = args.get("line_offset")
    line_limit = args.get("line_limit")
    if line_limit is None and "limit" in args and args.get("limit") is not None:
        try:
            lim = int(args["limit"])
            if lim <= 500:
                line_limit = lim
            else:
                max_chars = min(15000, max(100, lim))
        except (ValueError, TypeError) as exc:
            logger.debug("Ignoring non-integer spill limit arg: %s", exc)

    content, source = await _load_spilled_content(clean_id, effective_session=effective_session, executor=executor)

    if source == "blocked":
        return {
            "success": False,
            "blob_id": clean_id,
            "error": f"Security violation: Spilled context path '{clean_id}' is outside authorized spill directories or targets restricted files.",
        }

    if content is None:
        return {
            "success": False,
            "blob_id": clean_id,
            "error": f"Spilled context '{clean_id}' not found in database or disk caches.",
        }

    if grep_pattern:
        pattern_str = str(grep_pattern)
        regex = _compile_grep_regex(pattern_str)
        res_text, match_count, total_lines = _grep_content_lines(content, regex)
        return {
            "success": True,
            "blob_id": clean_id,
            "source": source,
            "grep_pattern": pattern_str,
            "match_count": match_count,
            "total_lines": total_lines,
            "content": res_text,
        }

    if line_offset is not None or line_limit is not None:
        l_offset = max(0, int(line_offset or 0))
        l_limit = min(500, max(1, int(line_limit or 100)))
        all_lines = content.splitlines()
        total_lines = len(all_lines)
        slice_lines = all_lines[l_offset : l_offset + l_limit]
        has_more_lines = (l_offset + len(slice_lines)) < total_lines

        formatted_slice = [f"  {l_offset + i + 1:5d} | {l}" for i, l in enumerate(slice_lines)]
        res_text = "\n".join(formatted_slice)
        return {
            "success": True,
            "blob_id": clean_id,
            "source": source,
            "line_offset": l_offset,
            "line_limit": l_limit,
            "returned_lines": len(slice_lines),
            "total_lines": total_lines,
            "has_more": has_more_lines,
            "next_line_offset": (l_offset + len(slice_lines)) if has_more_lines else None,
            "content": res_text,
        }

    total_len = len(content)
    slice_data = content[offset : offset + max_chars]
    has_more = (offset + len(slice_data)) < total_len

    return {
        "success": True,
        "blob_id": clean_id,
        "source": source,
        "offset": offset,
        "length": len(slice_data),
        "total_chars": total_len,
        "has_more": has_more,
        "next_offset": (offset + len(slice_data)) if has_more else None,
        "content": slice_data,
    }


@register_tool(
    "retrieve_spilled_context",
    aliases=["read_spilled_blob", "get_spilled_context"],
    category="SYSTEM",
    parallel_safe=True,
)
class RetrieveSpilledContextHandler(ToolHandler):
    name = "retrieve_spilled_context"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_retrieve_spilled_context(args, session=session, executor=executor, **kwargs)


# Register with unified_tool_registry
@unified_tool_registry.register(
    name="retrieve_spilled_context", category="SYSTEM", input_model=RetrieveSpilledContextInput
)
async def unified_retrieve_spilled_context(
    args: RetrieveSpilledContextInput,
    context: Any = None,
    session: Any = None,
    executor: Any = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Retrieve spilled tool observation or context from PostgreSQL context_spill_blobs or disk."""
    effective_session = session or getattr(context, "session", None) or getattr(executor, "session", None)
    effective_exec = executor or context
    return await handle_retrieve_spilled_context(
        args.model_dump(), session=effective_session, executor=effective_exec, **kwargs
    )
