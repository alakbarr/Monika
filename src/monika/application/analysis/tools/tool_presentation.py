# ==============================================================================
# Package: monika.application.analysis.tools
# File: tool_presentation.py
# ==============================================================================

"""
Canonical Tool Output Schemas & Multi-Surface Presentation Cards.
Decouples raw tool execution results from client presentation:
  - TerminalCard: Formatted command execution with exit code, timing, and streams.
  - DiffCard: Syntax-highlighted hunks for file creations, modifications, and deletions.
  - SearchCard: Query matches aggregated by file with match counts.
  - ReadCard: Paginated file reader view with syntax metadata.
  - WebCard: Web navigation summaries and DOM snapshot representations.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from typing import Any, Dict, List, Optional, Union

from monika.core.security.log_redactor import redact_sensitive_text


@dataclass
class TerminalCard:
    title: str
    command: str
    output: str
    exit_code: Optional[int] = None
    signal: Optional[str] = None
    execution_time_seconds: Optional[float] = None
    truncated: bool = False


@dataclass
class DiffCard:
    title: str
    path: str
    status: str  # "modified", "created", "deleted"
    old_text: Optional[str] = None
    new_text: Optional[str] = None
    hunks: List[str] = field(default_factory=list)
    insertions: int = 0
    deletions: int = 0


@dataclass
class SearchCard:
    title: str
    query: str
    total_matches: int
    matches_by_file: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    truncated: bool = False


@dataclass
class ReadCard:
    title: str
    path: str
    offset_line: int
    total_lines: int
    lines: List[str] = field(default_factory=list)
    language: Optional[str] = None


@dataclass
class WebCard:
    title: str
    url: str
    status_code: int
    summary: str
    content_snippet: Optional[str] = None


PresentationCard = Union[TerminalCard, DiffCard, SearchCard, ReadCard, WebCard]


def wrap_presentation_card(card: PresentationCard) -> Dict[str, Any]:
    """Wraps a typed presentation card in a standard envelope with card_type."""
    card_type_map = {
        TerminalCard: "terminal",
        DiffCard: "diff",
        SearchCard: "search",
        ReadCard: "read",
        WebCard: "web",
    }
    card_type = card_type_map.get(type(card), "generic")
    return {
        "card_type": card_type,
        "data": asdict(card),
    }


def serialize_card_json(card: PresentationCard) -> str:
    """Serializes presentation card to JSON string."""
    return json.dumps(wrap_presentation_card(card), indent=2)


def build_presentation_card(
    tool_name: str,
    tool_args: Dict[str, Any],
    tool_result: Any,
) -> Optional[PresentationCard]:
    """
    Construct a presentation card from raw tool execution inputs and results,
    passing all displayed text through sensitive secret redaction.
    """
    tn = (tool_name or "").lower().strip()
    res_str = redact_sensitive_text(str(tool_result or ""))

    # Terminal tools
    if tn in ("terminal", "bash", "terminal_run", "execute_command", "run_terminal"):
        cmd = redact_sensitive_text(str(tool_args.get("command") or ""))
        exit_code = 0 if "[ERROR" not in res_str and "[FAILED" not in res_str else 1
        return TerminalCard(
            title=f"Terminal: {cmd[:40]}..." if len(cmd) > 40 else f"Terminal: {cmd}",
            command=cmd,
            output=res_str[:4000],
            exit_code=exit_code,
            truncated=len(res_str) > 4000,
        )

    # File read tools
    if tn in ("read_file", "read", "view_file"):
        path = str(tool_args.get("path") or "")
        offset = int(tool_args.get("offset") or 1)
        raw_lines = res_str.splitlines()
        return ReadCard(
            title=f"File: {path}",
            path=path,
            offset_line=offset,
            total_lines=len(raw_lines),
            lines=raw_lines[:100],
        )

    # Diff and patch tools
    if tn in ("patch", "write_file", "apply_file_patch"):
        path = str(tool_args.get("path") or tool_args.get("target_path") or "")
        status = "created" if tn == "write_file" and tool_args.get("allow_overwrite") is False else "modified"
        old_str = redact_sensitive_text(str(tool_args.get("old_string") or ""))
        new_str = redact_sensitive_text(str(tool_args.get("new_string") or tool_args.get("content") or ""))
        return DiffCard(
            title=f"Edit: {path}",
            path=path,
            status=status,
            old_text=old_str[:1500] if old_str else None,
            new_text=new_str[:1500] if new_str else None,
            insertions=len(new_str.splitlines()) if new_str else 0,
            deletions=len(old_str.splitlines()) if old_str else 0,
        )

    # Search tools
    if tn in ("grep_search", "file_search", "code_search", "find_in_files"):
        query = redact_sensitive_text(str(tool_args.get("query") or tool_args.get("pattern") or ""))
        line_count = len(res_str.splitlines())
        return SearchCard(
            title=f"Search: {query}",
            query=query,
            total_matches=line_count,
            truncated=line_count > 50,
        )

    # Web tools
    if tn in ("web_search", "browser_navigate", "fetch_web_page"):
        url_or_q = redact_sensitive_text(str(tool_args.get("url") or tool_args.get("query") or ""))
        return WebCard(
            title=f"Web: {url_or_q[:50]}",
            url=url_or_q,
            status_code=200,
            summary=res_str[:500],
            content_snippet=res_str[:2000],
        )

    return None
