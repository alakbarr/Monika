# ==============================================================================
# File: tests/unit/application/analysis/test_tool_presentation.py
# ==============================================================================

import json
import pytest

from monika.application.analysis.tools.tool_presentation import (
    DiffCard,
    ReadCard,
    SearchCard,
    TerminalCard,
    WebCard,
    serialize_card_json,
    wrap_presentation_card,
)


def test_terminal_card_presentation():
    card = TerminalCard(
        title="Execute Unit Tests",
        command="pytest tests -q",
        output="== 10 passed in 1.2s ==",
        exit_code=0,
        execution_time_seconds=1.2,
    )
    wrapped = wrap_presentation_card(card)
    assert wrapped["card_type"] == "terminal"
    assert wrapped["data"]["command"] == "pytest tests -q"
    assert wrapped["data"]["exit_code"] == 0

    serialized = serialize_card_json(card)
    data = json.loads(serialized)
    assert data["card_type"] == "terminal"


def test_diff_card_presentation():
    card = DiffCard(
        title="Update Risk Gate",
        path="src/monika/domain/risk/risk_gate.py",
        status="modified",
        hunks=["@@ -10,3 +10,4 @@", "+    enforce_zero_leaks()"],
        insertions=1,
        deletions=0,
    )
    wrapped = wrap_presentation_card(card)
    assert wrapped["card_type"] == "diff"
    assert wrapped["data"]["insertions"] == 1


def test_search_and_read_cards():
    s_card = SearchCard(
        title="Find RiskGate Usages",
        query="class RiskGate",
        total_matches=3,
        matches_by_file={"risk_gate.py": [{"line": 166, "text": "class RiskGate:"}]},
    )
    assert wrap_presentation_card(s_card)["card_type"] == "search"

    r_card = ReadCard(
        title="Inspect RiskGate Header",
        path="src/monika/domain/risk/risk_gate.py",
        offset_line=1,
        total_lines=500,
        lines=["class RiskGate:"],
        language="python",
    )
    assert wrap_presentation_card(r_card)["card_type"] == "read"


def test_web_card_presentation():
    w_card = WebCard(
        title="Forex Calendar",
        url="https://www.forexfactory.com",
        status_code=200,
        summary="High-impact NFP release at 12:30 UTC",
    )
    assert wrap_presentation_card(w_card)["card_type"] == "web"
