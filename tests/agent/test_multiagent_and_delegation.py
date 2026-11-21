# ==============================================================================
# File: tests/agent/test_phase3_multiagent_and_delegation.py
# ==============================================================================

import asyncio
import pytest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from monika.core.primitives.worktree import SubagentWorktree
from monika.core.telemetry.delegation_live_log import LiveTranscriptWriter
from monika.application.analysis.subagent_spawner import SubagentResult
from monika.application.analysis.tools.domain.delegate_tool import handle_delegate_task, DelegateTaskInput
from monika.application.agent.moa_loop import (
    MoARuntime,
    MoAChatCompletions,
    trim_head_tail_context,
)


def test_subagent_worktree_lifecycle(tmp_path: Path):
    """Test SubagentWorktree creation, diff inspection, and cleanup."""
    with SubagentWorktree(subagent_id="test_sub_1", base_dir=tmp_path, use_git=False) as wt_path:
        assert wt_path.exists()
        # Create a file inside worktree
        test_file = wt_path / "hello.py"
        test_file.write_text("print('hello subagent')", encoding="utf-8")
        assert test_file.exists()

    # After exit with auto_cleanup, directory should be removed
    assert not wt_path.exists()


def test_live_transcript_writer(tmp_path: Path):
    """Test LiveTranscriptWriter live emission and reading recent events."""
    with LiveTranscriptWriter(subagent_id="test_sub_log", log_dir=tmp_path) as writer:
        writer.emit_event("start", "Subagent starting task")
        writer.emit_event("thought", "Analyzing technical indicators")
        writer.emit_event("finish", "Task completed", {"status": "ok"})

        events = writer.get_recent_events(limit=10)
        assert len(events) == 3
        assert events[0]["type"] == "start"
        assert events[1]["type"] == "thought"
        assert events[2]["type"] == "finish"
        assert events[2]["metadata"]["status"] == "ok"


@pytest.mark.asyncio
async def test_delegate_tool_execution(tmp_path: Path):
    """The delegate tool formats a successful worker result without a live provider."""
    params = DelegateTaskInput(
        task="Audit EURUSD trendline breakout on 1H timeframe",
        role="quant_analyst",
        context="RSI is 64, MACD bullish crossover",
        isolated_worktree=False,
    )

    with patch(
        "monika.application.analysis.subagent_spawner.SubagentWorker.run",
        new_callable=AsyncMock,
    ) as run_mock:
        run_mock.return_value = SubagentResult(
            worker_id="sub_test",
            role="quant_analyst",
            success=True,
            content="Breakout confirmed above 1.0850.",
        )
        result = await handle_delegate_task(params)

    assert "[SUBAGENT EXECUTION COMPLETE]" in result
    assert "Role: quant_analyst" in result
    assert "Status: Success" in result


@pytest.mark.asyncio
async def test_delegate_tool_execution_reports_failure_truthfully(tmp_path: Path):
    """A failed worker must not be described as a successful delegation."""
    params = DelegateTaskInput(
        task="Audit EURUSD trendline breakout on 1H timeframe",
        role="quant_analyst",
        context="RSI is 64, MACD bullish crossover",
        isolated_worktree=False,
    )

    with patch(
        "monika.application.analysis.subagent_spawner.SubagentWorker.run",
        new_callable=AsyncMock,
    ) as run_mock:
        run_mock.return_value = SubagentResult(
            worker_id="sub_fail",
            role="quant_analyst",
            success=False,
            content="",
            error="provider quota exhausted",
        )
        result = await handle_delegate_task(params)

    assert "Status: Failed" in result
    assert "failed under role" in result
    assert "addressed successfully" not in result
    assert "provider quota exhausted" in result


def test_moa_context_trimming():
    """Verify trim_head_tail_context truncates long tool outputs and limits message depth."""
    long_tool_output = "X" * 2000
    messages = [
        {"role": "system", "content": "You are Monika"},
        {"role": "user", "content": "Fetch market data"},
        {"role": "tool", "content": long_tool_output},
        {"role": "assistant", "content": "Received data"},
    ]

    pruned = trim_head_tail_context(messages, max_tool_chars=200, max_total_messages=10)
    assert len(pruned) == 4
    tool_msg = pruned[2]
    assert len(tool_msg["content"]) < 300
    assert "... [truncated" in tool_msg["content"]


def test_moa_chat_completions_facade():
    """Verify MoAChatCompletions produces OpenAI-compatible responses."""

    def mock_llm_caller(slot, msgs):
        label = slot.get("label", "Mock")
        return f"Response from {label}"

    runtime = MoARuntime(llm_caller=mock_llm_caller, default_preset="fast_scalp_moa")
    facade = MoAChatCompletions(runtime=runtime)

    messages = [
        {"role": "system", "content": "You are Monika"},
        {"role": "user", "content": "What is the scalping signal for BTC?"},
    ]

    res = facade.create(messages)
    assert "choices" in res
    assert len(res["choices"]) == 1
    assert "message" in res["choices"][0]
    assert "Response from" in res["choices"][0]["message"]["content"]
    assert "usage" in res
