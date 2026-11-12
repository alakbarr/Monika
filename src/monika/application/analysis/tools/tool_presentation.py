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

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Union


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
