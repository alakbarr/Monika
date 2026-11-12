# ==============================================================================
# Package: tests.analysis.tools
# File: test_interactive_question_and_goal.py
# ==============================================================================

"""
Unit tests for structured disambiguation (ask_question) and goal quiescence continuation.
"""

import pytest

from monika.application.agent.harness.goal_driver import (
    GoalQuiescenceWatcher,
    GoalSnapshot,
)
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


def test_goal_quiescence_watcher_evaluation():
    """Verify GoalQuiescenceWatcher identifies idle quiescence and active work states."""
    watcher = GoalQuiescenceWatcher()

    active_goal = GoalSnapshot(
        id="goal_1",
        revision=1,
        status="active",
        description="Execute EURUSD analysis",
    )

    # 1. Active subtasks -> Wait
    res_busy = watcher.evaluate_quiescence(active_goal, active_subtasks=2, pending_orders=0)
    assert res_busy["quiescent"] is False
    assert res_busy["action"] == "wait"

    # 2. Idle with no active subtasks -> Ready for completion evaluation
    res_idle = watcher.evaluate_quiescence(active_goal, active_subtasks=0, pending_orders=0)
    assert res_idle["quiescent"] is True
    assert res_idle["action"] == "evaluate_completion"

    # 3. Completed goal -> Terminate
    completed_goal = GoalSnapshot(
        id="goal_2",
        revision=2,
        status="completed",
        description="Completed goal",
    )
    res_done = watcher.evaluate_quiescence(completed_goal)
    assert res_done["quiescent"] is True
    assert res_done["action"] == "terminate"
