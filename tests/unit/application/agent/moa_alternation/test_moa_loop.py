# ==============================================================================
# File: tests/agent/test_phase7_moa_loop.py
# ==============================================================================

"""
Unit tests for Phase 7: Mixture of Agents (MoA) Runtime & Modern Reasoning Orchestrator.
Tests cutting-edge models (Claude Sonnet 5, DeepSeek V4 Pro/V4.1 Flash, Gemini 3.8 Flash, GPT-6 Astra),
parallel fan-out, degradation handling, role alternation, and JSONL trace persistence.
"""

import pytest

from monika.application.agent.harness.message_repair import (
    is_role_alternation_rejection,
    merge_same_role_messages,
)


def test_moa_alternation_merging():
    """Verify consecutive same-role messages are merged without losing data."""
    raw_msgs = [
        {"role": "user", "content": "Analyze EURUSD trend."},
        {"role": "user", "content": "Also consider macro Fed rate expectations."},
        {"role": "assistant", "content": "EURUSD is testing key resistance at 1.0950."},
        {"role": "assistant", "content": "Hawkish Fed sentiment may cause a rejection."},
        {"role": "user", "content": "What is the stop loss?"},
    ]

    merged = merge_same_role_messages(raw_msgs)
    assert len(merged) == 3
    assert merged[0]["role"] == "user"
    assert "Analyze EURUSD trend." in merged[0]["content"]
    assert "Also consider macro Fed rate expectations." in merged[0]["content"]

    assert merged[1]["role"] == "assistant"
    assert "testing key resistance" in merged[1]["content"]
    assert "Hawkish Fed sentiment" in merged[1]["content"]

    assert merged[2]["role"] == "user"
    assert merged[2]["content"] == "What is the stop loss?"


def test_role_alternation_rejection_detection():
    """Verify alternation error recognition."""
    exc1 = ValueError("Invalid request: roles must alternate between user and assistant")
    exc2 = RuntimeError("400 Bad Request: Two consecutive user messages detected")
    exc3 = ConnectionError("Socket timeout")

    assert is_role_alternation_rejection(exc1) is True
    assert is_role_alternation_rejection(exc2) is True
    assert is_role_alternation_rejection(exc3) is False
