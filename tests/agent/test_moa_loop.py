# ==============================================================================
# File: tests/agent/test_phase7_moa_loop.py
# ==============================================================================

"""
Unit tests for Phase 7: Mixture of Agents (MoA) Runtime & Modern Reasoning Orchestrator.
Tests cutting-edge models (Claude Sonnet 5, DeepSeek V4 Pro/V4.1 Flash, Gemini 3.8 Flash, GPT-6 Astra),
parallel fan-out, degradation handling, role alternation, and JSONL trace persistence.
"""

import json
import os
import tempfile
import pytest
from pathlib import Path

from monika.application.agent.moa_alternation import (
    destination_key,
    merge_same_role_messages,
    is_role_alternation_rejection,
)
from monika.application.agent.moa_trace import (
    save_moa_turn,
    get_trace_history,
    slot_metrics,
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


def test_moa_trace_persistence():
    """Verify trace saving and reading."""
    with tempfile.TemporaryDirectory() as tmpdir:
        sid = "session_test_001"
        proposer_traces = [
            slot_metrics(
                {"model": "deepseek-v4-pro", "provider": "deepseek"},
                label="DeepSeek-V4-Pro",
                output="Quant edge: Long",
                latency_ms=120.0,
                cost_usd=0.0004,
            ),
            slot_metrics(
                {"model": "gemini-3.8-flash", "provider": "google"},
                label="Gemini-3.8-Flash",
                output="Macro context: Neutral",
                latency_ms=85.0,
                cost_usd=0.0001,
            ),
        ]
        aggregator_trace = slot_metrics(
            {"model": "claude-sonnet-5", "provider": "anthropic"},
            label="Claude-Sonnet-5",
            output="Consensus: Execute selective scale-in",
            latency_ms=210.0,
            cost_usd=0.0012,
        )

        trace_file = save_moa_turn(
            session_id=sid,
            preset_name="trading_quant_moa",
            proposer_traces=proposer_traces,
            aggregator_trace=aggregator_trace,
            user_prompt="Analyze Gold H4 breakout",
            total_latency_ms=330.0,
            trace_dir=tmpdir,
        )

        assert trace_file is not None
        assert os.path.exists(trace_file)

        history = get_trace_history(sid, trace_dir=tmpdir)
        assert len(history) == 1
        rec = history[0]
        assert rec["session_id"] == sid
        assert rec["preset_name"] == "trading_quant_moa"
        assert len(rec["proposers"]) == 2
        assert rec["aggregator"]["label"] == "Claude-Sonnet-5"
        assert rec["total_cost_usd"] > 0
