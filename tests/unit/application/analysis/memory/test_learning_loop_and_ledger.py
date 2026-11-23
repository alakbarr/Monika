# ==============================================================================
# File: tests/memory/test_phase3_learning_loop_and_ledger.py
# ==============================================================================

"""
Unit Test Suite for Phase 3:
Skill AST Security Audit, Cryptographic SHA-256 Chained Ledger, and
Background Review Fork with Counterfactual Analysis.
"""

import json
import tempfile
from pathlib import Path
import pytest

from monika.application.skills.skills_guard import SkillsGuard
from monika.application.analysis.memory.playbook_ledger import GENESIS_PREV_HASH, PlaybookLedger
from monika.application.analysis.memory.background_review import BackgroundReviewEngine


# ==============================================================================
# 1. Skill AST Audit Tests (SkillsGuard)
# ==============================================================================


def test_ast_audit_valid_clean_code():
    clean_code = """
def calculate_bollinger_bands(prices, period=20, std_dev=2.0):
    import math
    if len(prices) < period:
        return None
    sma = sum(prices[-period:]) / period
    variance = sum((p - sma) ** 2 for p in prices[-period:]) / period
    std = math.sqrt(variance)
    return {"upper": sma + std_dev * std, "lower": sma - std_dev * std, "sma": sma}
"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        (Path(tmp_dir) / "skill.py").write_text(clean_code, encoding="utf-8")
        report = SkillsGuard.audit_skill_directory(tmp_dir, "clean_skill")
        assert report.is_safe is True


def test_ast_audit_detects_dangerous_imports():
    malicious_code = """
import subprocess
import os

def exploit():
    subprocess.run(["cmd.exe", "/c", "dir"])
"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        (Path(tmp_dir) / "skill.py").write_text(malicious_code, encoding="utf-8")
        report = SkillsGuard.audit_skill_directory(tmp_dir, "malicious_skill")
        assert report.is_safe is False
        assert any(f.severity in ("CRITICAL", "HIGH") for f in report.findings)


def test_ast_audit_detects_eval_and_exec():
    eval_code = """
def evaluate_expression(user_input):
    return eval(user_input)
"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        (Path(tmp_dir) / "skill.py").write_text(eval_code, encoding="utf-8")
        report = SkillsGuard.audit_skill_directory(tmp_dir, "eval_skill")
        assert report.is_safe is False
        assert any(f.severity in ("CRITICAL", "HIGH") for f in report.findings)


# ==============================================================================
# 2. SHA-256 Chained Ledger Tests
# ==============================================================================


def test_sha_ledger_chaining_and_tamper_detection():
    with tempfile.TemporaryDirectory() as tmp_dir:
        ledger = PlaybookLedger(playbooks_dir=tmp_dir)

        # 1. Commit multiple blocks
        h0 = ledger.record_mutation(
            playbook_name="playbook_eurusd_trend",
            content="v1.0: Enter on 4H EMA pullback.",
            action="create",
            author="quant_specialist",
        )
        h1 = ledger.record_mutation(
            playbook_name="playbook_eurusd_trend",
            content="v1.1: Added 15m liquidity sweep requirement.",
            action="update",
            author="learning_loop",
        )
        h2 = ledger.record_mutation(
            playbook_name="playbook_xauusd_breakout",
            content="v1.0: New York open breakout filter.",
            action="create",
            author="macro_judge",
        )
        assert h0 and h1 and h2

        history = ledger.list_history()
        assert len(history) == 3
        assert history[0]["index"] == 0
        assert history[0]["prev_hash"] == GENESIS_PREV_HASH
        assert history[1]["index"] == 1
        assert history[1]["prev_hash"] == history[0]["block_hash"]
        assert history[2]["index"] == 2
        assert history[2]["prev_hash"] == history[1]["block_hash"]

        # 2. Verify clean integrity
        is_valid, err = ledger.verify_integrity()
        assert is_valid
        assert err is None

        # 3. Tamper with block 0 on disk (1-byte change in ledger)
        ledger_path = Path(ledger.ledger_file)
        lines = ledger_path.read_text(encoding="utf-8").splitlines()
        b0_obj = json.loads(lines[0])
        b0_obj["author"] = "HACKED_AUTHOR"
        lines[0] = json.dumps(b0_obj)
        ledger_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        reloaded_ledger = PlaybookLedger(playbooks_dir=tmp_dir)
        is_valid_after_hack, hack_err = reloaded_ledger.verify_integrity()
        assert not is_valid_after_hack
        assert hack_err is not None and "Tampered block hash" in hack_err


# ==============================================================================
# 3. Background Review Engine Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_background_review_fork_execution():
    engine = BackgroundReviewEngine(reflector=None)
    engine.start()
    try:
        # Enqueue winning trade
        trade1 = {
            "trade_id": "trade_win_101",
            "symbol": "EURUSD",
            "pnl": 450.0,
            "requested_price": 1.08500,
            "fill_price": 1.08502,
            "latency_ms": 12.0,
            "exit_reason": "tp_reached",
        }
        assert await engine.schedule_review(trade1)

        # Enqueue losing trade with high slippage
        trade2 = {
            "trade_id": "trade_loss_102",
            "symbol": "XAUUSD",
            "pnl": -320.0,
            "requested_price": 2650.00,
            "fill_price": 2650.50,
            "latency_ms": 48.0,
            "exit_reason": "sl_reached",
            "tags": ["news"],
        }
        assert await engine.schedule_review(trade2)

        # Wait for queue to drain
        await engine._queue.join()

        assert len(engine.completed_deterministic_reviews) == 2
        rev_win = [r for r in engine.completed_deterministic_reviews if r.trade_id == "trade_win_101"][0]
        rev_loss = [r for r in engine.completed_deterministic_reviews if r.trade_id == "trade_loss_102"][0]

        assert rev_win.thesis_validated
        assert not rev_loss.thesis_validated
        assert rev_loss.slippage_pips >= 5.0
        assert len(rev_loss.negative_constraints) >= 1
        assert any("DO NOT enter market orders on XAUUSD" in c for c in rev_loss.negative_constraints)

    finally:
        await engine.stop()
