# ==============================================================================
# File: tests/unit/application/agent/harness/test_turn_journal_and_crash_recovery.py
# ==============================================================================

"""
Unit tests for Event-Sourced Turn Journal & Anti-Orphan Crash Recovery (Phase 3).
Verifies:
- Monotonic sequence numbering and event persistence
- Orphaned tool call detection upon simulated crash/restart
- Fail-closed broker reconciliation lock for financial mutations
- Clean synthetic recovery for non-financial operations
- Integration with TurnToolPipeline
"""

import collections
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.harness.turn_journal import (
    FINANCIAL_MUTATION_TOOLS,
    TurnJournal,
)
from monika.application.agent.harness.turn_tool_pipeline import (
    ToolExecutionTracking,
    TurnToolPipeline,
)
from monika.application.agent.turn_phase_machine import TurnPhase, TurnState


def make_tracking() -> ToolExecutionTracking:
    return ToolExecutionTracking(
        tool_calls_made=0,
        consecutive_tool_sig=None,
        repeated_tool_count=0,
        total_sig_counts=collections.defaultdict(int),
        sliding_window_sigs=collections.deque(),
        called_tools=set(),
        persisted_mandatory_tools=set(),
        unpersisted_validation_failures=set(),
    )


def test_turn_journal_sequence_and_events():
    """Verify monotonic sequence incrementing and event storage."""
    journal = TurnJournal(db_path=":memory:")
    try:
        t_id = "test_turn_001"
        s_id = "sess_abc"

        s1 = journal.record_turn_started(t_id, s_id, 1, user_prompt="Analyze EURUSD")
        assert s1 == 1

        s2 = journal.record_tool_dispatched(t_id, s_id, "call_1", "get_market_quote", {"symbol": "EURUSD"})
        assert s2 == 2

        s3 = journal.record_tool_completed(t_id, s_id, "call_1", "get_market_quote", False, {"bid": 1.0850})
        assert s3 == 3

        s4 = journal.record_turn_completed(t_id, s_id, 1, success=True)
        assert s4 == 4
    finally:
        journal.close()


def test_crash_recovery_non_financial_orphan():
    """Verify clean synthetic resolution when a non-financial tool is interrupted by crash."""
    journal = TurnJournal(db_path=":memory:")
    try:
        t_id = "turn_read_crash"
        s_id = "sess_read"

        journal.record_turn_started(t_id, s_id, 1, user_prompt="Fetch info")
        journal.record_tool_dispatched(t_id, s_id, "call_read_1", "get_market_quote", {"symbol": "GBPUSD"})
        # Process terminates here (no TOOL_COMPLETED, no TURN_COMPLETED)

        report = journal.recover_pending_journals(session_id=s_id)
        assert report["broker_reconciliation_required"] is False
        assert len(report["unreconciled_turns"]) == 1
        assert len(report["synthetic_resolutions"]) == 1
        assert report["synthetic_resolutions"][0]["tool_name"] == "get_market_quote"
        assert report["synthetic_resolutions"][0]["resolution"] == "interrupted_by_restart"

        # Active reconciliation lock should NOT be set
        assert journal.is_broker_reconciliation_required(s_id) is False
    finally:
        journal.close()


def test_crash_recovery_financial_mutation_orphan_fails_closed():
    """Verify orphaned financial mutation triggers mandatory broker reconciliation lock."""
    journal = TurnJournal(db_path=":memory:")
    try:
        t_id = "turn_fin_crash"
        s_id = "sess_trade"

        journal.record_turn_started(t_id, s_id, 1, user_prompt="Execute buy")
        journal.record_tool_dispatched(
            t_id,
            s_id,
            "call_order_99",
            "execute_order",
            {"symbol": "XAUUSD", "volume": 0.1, "action": "BUY"},
        )
        # Power cut / crash mid-execution!

        report = journal.recover_pending_journals(session_id=s_id)
        assert report["broker_reconciliation_required"] is True
        assert len(report["orphaned_mutations"]) == 1
        assert report["orphaned_mutations"][0]["tool_name"] == "execute_order"
        assert report["orphaned_mutations"][0]["call_id"] == "call_order_99"

        # Reconciliation lock MUST be active
        assert journal.is_broker_reconciliation_required(s_id) is True

        # Clear reconciliation with evidence
        journal.clear_broker_reconciliation(s_id, reconciliation_evidence="Broker ticket #12345 verified filled.")
        assert journal.is_broker_reconciliation_required(s_id) is False
    finally:
        journal.close()


@pytest.mark.asyncio
async def test_turn_tool_pipeline_blocks_during_active_reconciliation_lock():
    """Verify TurnToolPipeline fail-closed rejection when broker reconciliation lock is active."""
    journal = TurnJournal(db_path=":memory:")
    s_id = "sess_locked_pipeline"
    t_id = "turn_locked_pipeline"

    # Set up active lock
    journal.record_turn_started("turn_old", s_id, 1)
    journal.record_tool_dispatched("turn_old", s_id, "call_99", "propose_trade", {"symbol": "EURUSD"})
    journal.recover_pending_journals(session_id=s_id)
    assert journal.is_broker_reconciliation_required(s_id) is True

    # Setup mock harness
    harness = MagicMock()
    harness.settings = {}
    harness.journal = journal
    harness.guardrail_controller.validate_tool_call.return_value = MagicMock(allowed=True)
    harness.compactor.check_tool_family_quota.return_value = (True, "")
    harness.compactor.micro_prune = lambda c, **kw: c
    harness.general_tool_pruner.prune_text = lambda t, **kw: t
    harness.data_dedup.check_and_record.return_value = None
    harness._log_tool_call = AsyncMock()

    turn_state = TurnState(
        turn_id=t_id,
        session_id=s_id,
        user_prompt="Place order",
        current_phase=TurnPhase.TOOL_ROUND,
    )

    executor = MagicMock()
    executor.execute = AsyncMock(return_value={"ticket": 9999})

    tool_blocks = [{"id": "call_new_trade", "name": "propose_trade", "input": {"symbol": "EURUSD", "decision": "BUY"}}]

    res = await TurnToolPipeline.execute_tools(
        harness=harness,
        session=None,
        executor=executor,
        tool_use_blocks=tool_blocks,
        final_text="",
        stage_name="stage2_execution",
        stage_symbol=None,
        turns=1,
        effective_max_turns=10,
        tracking=make_tracking(),
        turn_state=turn_state,
        active_tools=[],
        prefetch_satisfied_tools=None,
        kwargs={},
    )

    results = res.tool_results
    assert len(results) == 1
    # Financial mutation MUST be blocked
    content_str = results[0]["content"]
    assert "Mechanical Invariant Rejection" in content_str
    assert "BROKER_RECONCILIATION_REQUIRED" in content_str
    assert "Financial mutation blocked" in content_str

    # Executor MUST NOT have been called
    executor.execute.assert_not_called()
    journal.close()


def test_turn_journal_default_path_uses_data_dir_and_closes_cleanly(tmp_path, monkeypatch):
    """Verify default TurnJournal path routes via get_data_dir() (no CWD leak) with zero ResourceWarnings."""
    import gc
    import warnings
    from monika.application.agent.harness.turn_journal import close_turn_journal, get_turn_journal

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    close_turn_journal()
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            journal = get_turn_journal()
            expected_path = tmp_path.resolve() / "journals" / "turn_journal.db"
            assert journal.db_path == str(expected_path)
            assert expected_path.exists()

            journal.record_turn_started("turn_cwd_1", "sess_cwd", 1, "test")
            report = journal.recover_pending_journals(session_id="sess_cwd")
            assert report["unreconciled_turns"] == ["turn_cwd_1"]
            gc.collect()
        resource_warnings = [w for w in caught if issubclass(w.category, ResourceWarning)]
        assert resource_warnings == []
    finally:
        close_turn_journal()
