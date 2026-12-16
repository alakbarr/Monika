# ==============================================================================
# File: tests/providers/test_universal_provider.py
# ==============================================================================

"""
Unit Test Suite for Stage 5:
Universal Provider Fabric, Backend Identity, Failure Scope Candidate Skipping,
Streaming Think Scrubber, Decimal Pricing Accounting, and Trajectory Compression.
"""

from types import SimpleNamespace
import pytest

from monika.infrastructure.providers.backend_identity import (
    BackendIdentity,
    FailoverCandidateSkipper,
    FailureScope,
)
from monika.infrastructure.providers.streaming_think_scrubber import StreamingThinkScrubber
from monika.application.agent.harness.context_compressor import MessageBudgeter
from monika.core.streaming.stream_scrubber import StatefulStreamScrubber
from monika.core.analytics.pricing import (
    CanonicalUsage,
    cost_usd,
    cost_from_canonical,
    get_price,
)


# ==============================================================================
# 1. Backend Identity & Candidate Skipper Tests
# ==============================================================================


def test_backend_identity_and_candidate_skipping():
    skipper = FailoverCandidateSkipper(ttl_seconds=60.0)

    id_opus = BackendIdentity.create("anthropic", "claude-opus-5", api_key="sk-ant-key-1")
    id_sonnet = BackendIdentity.create("anthropic", "claude-sonnet-5", api_key="sk-ant-key-1")
    id_gemini = BackendIdentity.create("gemini", "gemini-2.5-flash", api_key="sk-gem-key-2")

    # Initial state: no skips
    skip, _ = skipper.should_skip(id_opus)
    assert not skip

    # Case 1: MODEL failure scope (e.g., 404 Model Not Found on opus)
    skipper.record_failure(id_opus, FailureScope.MODEL)
    skip_opus, _ = skipper.should_skip(id_opus)
    skip_sonnet, _ = skipper.should_skip(id_sonnet)
    assert skip_opus is True
    assert skip_sonnet is False  # sonnet still valid

    # Case 2: CREDENTIAL failure scope (e.g., 401 Unauthorized or 402 Insufficient Balance)
    skipper.record_failure(id_sonnet, FailureScope.CREDENTIAL)
    skip_sonnet_after, reason = skipper.should_skip(id_sonnet)
    assert skip_sonnet_after is True
    assert "Credential" in reason

    # Gemini with different key should NOT be skipped
    skip_gemini, _ = skipper.should_skip(id_gemini)
    assert skip_gemini is False


# ==============================================================================
# 2. Streaming Think Scrubber Tests
# ==============================================================================


def test_streaming_think_scrubber_complete_flow():
    scrubber = StreamingThinkScrubber()

    # Stream chunks where <think> tag is split across chunks
    chunks = [
        "Trade signal: ",
        "<th",
        "ink>The RSI is oversold at 25 and MACD is crossing.",
        "</th",
        "ink>BUY EURUSD at 1.0850",
    ]

    for ch in chunks:
        scrubber.feed_chunk(ch)
    scrubber.finalize()

    # Clean content emitted to user
    assert scrubber.total_content == "Trade signal: BUY EURUSD at 1.0850"
    # Thought traces preserved separately
    assert scrubber.total_thinking == "The RSI is oversold at 25 and MACD is crossing."


# ==============================================================================
# 3. CanonicalUsage & Decimal Token Accounting Tests
# ==============================================================================


def test_canonical_usage_anthropic_no_double_cache_deduction():
    # Anthropic mock usage: input_tokens is uncached, cache_read_input_tokens is cached
    mock_usage = SimpleNamespace(
        input_tokens=1000,
        output_tokens=500,
        cache_read_input_tokens=4000,
        cache_creation_input_tokens=0,
    )
    usage = CanonicalUsage.from_anthropic(mock_usage)
    assert usage.input_tokens == 1000
    assert usage.cache_read_tokens == 4000
    assert usage.output_tokens == 500

    # Pricing calculation for claude-sonnet-4.5 ($3 / $0.30 / $15)
    cost = cost_from_canonical("claude-sonnet-4.5", usage, provider="anthropic")
    # Expected: (1000/1M * 3.00) + (4000/1M * 0.30) + (500/1M * 15.00)
    # = 0.003 + 0.0012 + 0.0075 = 0.011700
    assert cost == 0.011700


def test_canonical_usage_openai_separation():
    mock_usage = SimpleNamespace(
        prompt_tokens=5000,
        completion_tokens=200,
        prompt_tokens_details=SimpleNamespace(cached_tokens=4000),
    )
    usage = CanonicalUsage.from_openai(mock_usage)
    assert usage.input_tokens == 1000  # 5000 - 4000
    assert usage.cache_read_tokens == 4000
    assert usage.output_tokens == 200


# ==============================================================================
# 4. Message Budgeter Boundary Snapping & Stream Thinking Scrubber Tests
# ==============================================================================


def test_message_budgeter_boundary_snapping_and_tool_pruning():
    messages = [
        {"role": "system", "content": "You are Monika institutional agent."},  # Head anchor 1
        {"role": "user", "content": "Initial trade goal: backtest strategy A."},  # Head anchor 2
        {"role": "assistant", "content": "Checking instrument specs.", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "A" * 200},
        {"role": "user", "content": "Intermediate query"},
        {"role": "assistant", "content": "Intermediate answer"},
        {"role": "user", "content": "Recent question 1"},
        {"role": "assistant", "content": "Recent answer 1"},
        {"role": "user", "content": "Recent question 2"},
        {"role": "assistant", "content": "Recent answer 2"},
    ]

    head, middle, tail = MessageBudgeter.split_boundaries(messages, tail_turns=2)
    assert head[0]["content"] == "You are Monika institutional agent."
    assert head[1]["content"] == "Initial trade goal: backtest strategy A."
    assert tail[-1]["content"] == "Recent answer 2"
    assert MessageBudgeter.is_balanced_tool_boundary(head + middle + tail, len(head) + len(middle)) is True

    pruned = MessageBudgeter.prune_oversized_tool_results(messages, threshold_chars=100, head_chars=40, tail_chars=20)
    assert len(pruned[3]["content"]) < 200
    assert "pruned" in pruned[3]["content"]


def test_stream_scrubber_strips_think_and_cognitive_anatomy():
    raw_text = (
        "<think>Planning internal steps</think>\n"
        "<cognitive_anatomy>\n"
        "[ROLE]: Senior Macro Strategist\n"
        "[STOP CONDITIONS]: Invalidation at 2640\n"
        "</cognitive_anatomy>\n"
        "Gold shows institutional accumulation."
    )
    cleaned = StatefulStreamScrubber.scrub_text(raw_text)
    assert "<think>" not in cleaned
    assert "<cognitive_anatomy>" not in cleaned
    assert "</cognitive_anatomy>" not in cleaned
    assert "[ROLE]: Senior Macro Strategist" not in cleaned
    assert "Gold shows institutional accumulation." in cleaned
