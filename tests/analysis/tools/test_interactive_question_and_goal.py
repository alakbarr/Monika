# ==============================================================================
# Package: tests.analysis.tools
# File: test_interactive_question_and_goal.py
# ==============================================================================

"""
Unit tests for structured disambiguation (ask_question) and goal quiescence continuation.
"""

import pytest

from monika.application.analysis.tools.definitions.system import ASK_QUESTION
from monika.application.analysis.tools.handlers.interactive_question import (
    handle_ask_question,
)


def test_ask_question_schema_structure():
    """Verify ASK_QUESTION adheres to canonical tool schema standards."""
    assert ASK_QUESTION["name"] == "ask_question"
    props = ASK_QUESTION["input_schema"]["properties"]
    assert "questions" in props
    assert "questions" in ASK_QUESTION["input_schema"]["required"]


@pytest.mark.asyncio
async def test_handle_ask_question_formatting():
    """Verify handle_ask_question formats options, detects recommendations, and bounds counts."""
    questions_input = [
        {
            "question": "Which timeframe should be analyzed?",
            "options": ["(Recommended) M15 and H1", "H4 only", "M5 only"],
            "is_multi_select": False,
        },
        {
            "question": "Should pending orders be cancelled before weekend?",
            "options": ["Yes, cancel all", "(Recommended) Keep trailing stops"],
            "is_multi_select": True,
        },
    ]

    res = await handle_ask_question(questions_input)
    assert res["status"] == "awaiting_user_selection"
    assert res["question_count"] == 2
    assert len(res["questions"]) == 2

    q1 = res["questions"][0]
    assert q1["recommended"] == "(Recommended) M15 and H1"
    assert q1["is_multi_select"] is False

    q2 = res["questions"][1]
    assert q2["recommended"] == "(Recommended) Keep trailing stops"
    assert q2["is_multi_select"] is True
