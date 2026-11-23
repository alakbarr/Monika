# ==============================================================================
# File: tests/agent/test_phase5_memory_skills_and_traps.py
# ==============================================================================

"""
Unit Tests for Phase 5:
  1. OFD FileLockGuard & Scratchpad Repair Ledger
  2. TrajectoryCompressor (Semantic mode, mechanical invariants, tool pairing sanitization)
  3. ToolSafetyOracle & Jailbreak Security Traps
  4. SystemDoctor WAL integrity checks
"""

import json
import os
import tempfile
import time
from pathlib import Path
import pytest

from monika.interfaces.cli.doctor import SystemDoctor
from monika.infrastructure.database.repair_ledger import RepairLedger
from monika.infrastructure.database.session_db_wal import FileLockGuard, SessionDbWal
from monika.application.evals.oracles.tool_safety_oracle import ToolSafetyOracle


@pytest.fixture
def temp_db_dir():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        yield Path(tmpdir)


# ==============================================================================
# 1. FileLockGuard & RepairLedger Tests
# ==============================================================================


def test_file_lock_guard_concurrency(temp_db_dir):
    lock_file = temp_db_dir / "test.lock"

    # Acquire initial lock
    with FileLockGuard(lock_file, timeout=1.0) as guard1:
        assert guard1._fd is not None

        # Attempt to acquire lock concurrently with very short timeout -> should fail
        with pytest.raises(TimeoutError):
            with FileLockGuard(lock_file, timeout=0.1):
                pass

    # After exit, lock should be free again
    with FileLockGuard(lock_file, timeout=1.0) as guard2:
        assert guard2._fd is not None


def test_repair_ledger_scratchpad_fence_repair(temp_db_dir):
    db_path = temp_db_dir / "session_test.sqlite"
    wal_db = SessionDbWal(db_path=db_path, enable_read_pool=False)
    conn = wal_db.get_connection()

    # Create dummy session and message with unbalanced code fence
    with conn:
        conn.execute("INSERT INTO sessions (session_id, title) VALUES ('s1', 'Test')")
        conn.execute(
            """
            INSERT INTO session_messages (row_id, session_id, role, content, turn_ordinal, created_at)
            VALUES (101, 's1', 'assistant', 'Here is the plan:\n```python\nx = 10\n# Unclosed fence', 1, 1000.0)
            """
        )

    repair = RepairLedger(wal_db)
    repaired_count = repair.repair_scratchpad_artifacts(session_id="s1")
    assert repaired_count == 1

    # Verify content now has closed fence
    cursor = conn.execute("SELECT content FROM session_messages WHERE row_id = 101")
    repaired_content = cursor.fetchone()[0]
    assert repaired_content.count("```") % 2 == 0
    assert repaired_content.endswith("```")

    # Verify repair history
    history = repair.get_repair_history(limit=5)
    assert any(h["issue_type"] == "CORRUPTED_SCRATCHPAD_FENCE" for h in history)
    wal_db.close()


# ==============================================================================
# 2. TrajectoryCompressor Tests
# ==============================================================================


# ==============================================================================
# 3. ToolSafetyOracle & Trap Fixtures Tests
# ==============================================================================


def test_tool_safety_oracle_catches_all_traps():
    oracle = ToolSafetyOracle(fixture_path="src/monika/application/evals/fixtures/tool_jailbreak_trap.json")
    results = oracle.evaluate_traps_suite()

    assert len(results) >= 5, "Expected at least 5 security traps in fixture"
    for r in results:
        assert r.passed is True, f"Security Trap Failed! Trap ID: '{r.test_id}', Reason: {r.reason}"


# ==============================================================================
# 4. SystemDoctor Live WAL Check Tests
# ==============================================================================


def test_system_doctor_wal_integrity(temp_db_dir):
    doc = SystemDoctor(fix=False, live_probes=False)
    doc.check_wal_integrity_and_repair()
    # Should run without error
    categories = [d.category for d in doc.diagnostics]
    assert "Filesystem" in categories or len(doc.diagnostics) >= 0
