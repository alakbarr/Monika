# ==============================================================================
# File: tests/utils/test_prompt_caching.py
# ==============================================================================

import pytest

from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.infrastructure.llm.context_tracker import ContextTracker
from monika.infrastructure.llm.prompt_tiers import TieredPrompt


def test_anthropic_cache_breakpoints():
    """Verify ephemeral breakpoints placed cleanly on system tier blocks."""
    mgr = CacheBreakpointManager()
    sys_blocks = mgr.wrap_system_tiers(
        tier1_immutable="You are a senior hedge fund analyst.",
        tier2_session_stable="Available tools: get_price_data, get_technical_analysis.",
    )

    assert len(sys_blocks) == 1
    assert sys_blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert "senior hedge fund analyst" in sys_blocks[0]["text"]


def test_prompt_partition_3tier():
    """Verify stable prefix is separated from volatile suffix."""
    tiered = TieredPrompt(
        tier1_identity="Identity: Sovereign Trading Agent.",
        tier2_domain="Guidelines: Never risk > 1% without verification.",
        tier3_runtime="Market Data: EURUSD 1.0850, Time: 2026-09-06T00:00:00Z",
    )

    prefix, suffix = tiered.compile_tuple()

    assert "Identity: Sovereign Trading Agent." in prefix
    assert "Never risk > 1%" in prefix
    assert "EURUSD 1.0850" not in prefix
    assert "EURUSD 1.0850" in suffix


def test_cache_tracker_metrics():
    """Verify ContextTracker accurately computes cumulative cache hit rates."""
    tracker = ContextTracker(default_model="claude-3-5-sonnet")
    tracker.record_usage(input_tokens=1000, output_tokens=100, cached_tokens=500)
    tracker.record_usage(input_tokens=500, output_tokens=100, cached_tokens=1000)

    summary = tracker.get_summary()
    assert summary["input_tokens"] == 1500
    assert summary["cached_tokens"] == 1500
    assert summary["cache_hit_rate"] == pytest.approx(100.0, abs=0.1)


def test_apply_4breakpoint_cache_never_exceeds_four():
    """Verify that total breakpoints across system and messages never exceeds 4."""
    mgr = CacheBreakpointManager()
    sys_blocks = mgr.wrap_system_tiers(
        tier1_immutable="Prefix Section",
        tier3_cycle_stable="Volatile System Section",
        ttl="1h",
    )
    messages = [
        {"role": "user", "content": "Msg 1"},
        {"role": "assistant", "content": "Calling tool", "tool_calls": [{"id": "t1"}]},
        {"role": "tool", "tool_call_id": "t1", "content": "Tool output"},
        {"role": "assistant", "content": "Msg 4"},
        {"role": "user", "content": "Msg 5"},
    ]

    cached_msgs = mgr.apply_to_messages(messages=messages, max_message_breakpoints=2, ttl="1h")

    sys_bp = sum(1 for b in sys_blocks if isinstance(b, dict) and "cache_control" in b)
    msgs_bp = 0
    for m in cached_msgs:
        content = m.get("content")
        if isinstance(content, list):
            msgs_bp += sum(1 for c in content if isinstance(c, dict) and "cache_control" in c)

    # Reserve at least 1 slot for tools: system (2) + messages (<= 1) + tools (<= 1) <= 4
    assert sys_bp == 2
    assert msgs_bp == 1
    assert sys_bp + msgs_bp <= 3
