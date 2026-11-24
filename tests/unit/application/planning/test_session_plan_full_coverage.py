"""Full-coverage unit tests for application/planning/session_plan.py."""

from __future__ import annotations

from monika.application.planning.session_plan import SessionPlan


def test_session_plan_full_coverage() -> None:
    orig_store = dict(SessionPlan._store)
    SessionPlan._store.clear()
    try:
        # Trigger eviction when _MAX_SESSIONS is reached (L37-39)
        for i in range(SessionPlan._MAX_SESSIONS):
            SessionPlan(f"evict_{i}", goal="fill")
        SessionPlan("overflow_session", goal="keep")
        assert len(SessionPlan._store) == SessionPlan._MAX_SESSIONS - 50 + 1

        # Existing session lookup (L34->49) and empty goal/default session ID
        same = SessionPlan.get_or_create("overflow_session", goal="ignored")
        assert same.get_plan()["goal"] == "keep"
        assert same.update_task(-1, "DONE") is False
        assert same.update_task(99, "DONE") is False

        # Task trim at >= 50 + update without note (L65, L76->78)
        for j in range(51):
            same.add_task(f"task_{j}")
        assert len(same.get_plan()["tasks"]) == 50
        assert same.update_task(0, "DONE") is True
        assert "note" not in same.get_plan()["tasks"][0]
        assert "task_50" in same.summary_text()

        # Clear present then absent session (L100->102)
        same.clear()
        same.clear()
        assert "overflow_session" not in SessionPlan._store
    finally:
        SessionPlan._store.clear()
        SessionPlan._store.update(orig_store)
