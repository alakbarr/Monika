# ==============================================================================
# File: tests/unit/infrastructure/providers/test_provider_telemetry_invariants.py
# Description: Regression tests for prompt cache hit rate formula, token accounting
# invariants across all provider adapters, and explicit task_role attribution.
# ==============================================================================

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.infrastructure.database.models import TokenUsageLog
from monika.infrastructure.llm.context_tracker import ContextTracker
from monika.infrastructure.providers.anthropic import AnthropicProvider
from monika.infrastructure.providers.base.token_flush import TokenFlushWorkerRuntime
from monika.infrastructure.providers.base_provider import BaseLLMClient
from monika.infrastructure.providers.openai_provider import OpenAIProvider
from monika.infrastructure.providers.typesafe_provider import TypeSafeProvider


def _make_token_capture_session():
    saved_logs: list[TokenUsageLog] = []
    mock_db_sess = MagicMock()
    mock_db_sess.add = MagicMock(side_effect=saved_logs.append)
    mock_db_sess.add_all = MagicMock(side_effect=saved_logs.extend)

    async def _noop_commit():
        return None

    mock_db_sess.commit = _noop_commit

    @asynccontextmanager
    async def _fake_get_session():
        yield mock_db_sess

    return saved_logs, _fake_get_session


def test_context_tracker_hit_rate_invariant_no_double_counting():
    """Invariant: input_tokens represents total prompt tokens.
    Hit rate must be cached_tokens / input_tokens without adding cached_tokens again."""
    tracker = ContextTracker(default_model="claude-3-5-sonnet")

    tracker.record_usage(input_tokens=10000, output_tokens=1000, cached_tokens=5000)
    assert pytest.approx(tracker.get_cache_hit_rate(), 0.01) == 50.0

    tracker.reset()
    tracker.record_usage(input_tokens=10000, output_tokens=1000, cached_tokens=10000)
    assert pytest.approx(tracker.get_cache_hit_rate(), 0.01) == 100.0


def test_deepseek_miss_tokens_not_mapped_to_cache_creation():
    """DeepSeek prompt_cache_miss_tokens represents uncached tokens, NOT cache creation tokens."""
    usage_dict = {
        "prompt_tokens": 4000,
        "completion_tokens": 200,
        "prompt_cache_hit_tokens": 3500,
        "prompt_cache_miss_tokens": 500,
    }
    inp, outp, cached, thinking, exact_cost, cache_creation = OpenAIProvider._extract_usage(usage_dict)
    assert inp == 4000
    assert outp == 200
    assert cached == 3500
    assert cache_creation == 0, f"Expected cache_creation=0 for DeepSeek, got {cache_creation}"

    usage_obj = MagicMock()
    usage_obj.prompt_tokens = 4000
    usage_obj.completion_tokens = 200
    usage_obj.prompt_tokens_details = None
    usage_obj.prompt_cache_hit_tokens = 3500
    usage_obj.prompt_cache_miss_tokens = 500
    usage_obj.completion_tokens_details = None
    usage_obj.total_cost = None
    usage_obj.cost = None
    usage_obj.model_extra = None

    inp_o, outp_o, cached_o, thinking_o, cost_o, creation_o = OpenAIProvider._extract_usage(usage_obj)
    assert inp_o == 4000
    assert outp_o == 200
    assert cached_o == 3500
    assert creation_o == 0, f"Expected cache_creation=0 for DeepSeek object, got {creation_o}"


@pytest.mark.asyncio
async def test_deepseek_streaming_includes_stream_options():
    """DeepSeek streaming must include stream_options={'include_usage': True} to avoid telemetry blackout."""
    provider = OpenAIProvider(
        model="deepseek-chat",
        api_key="test-key",
        settings={"llm": {"deepseek": {"streaming": {"enabled": True}}}},
    )
    captured_kwargs = {}

    async def mock_call(**kwargs):
        captured_kwargs.update(kwargs)
        mock_resp = MagicMock()
        mock_resp.choices = [MagicMock()]
        mock_resp.choices[0].message.content = "ok"
        mock_resp.usage = None
        return mock_resp

    provider.client = MagicMock()
    provider.client.chat.completions.create = AsyncMock(side_effect=mock_call)
    res = await provider.generate("hi")

    assert res == "ok"
    assert captured_kwargs.get("stream") is True
    assert captured_kwargs.get("stream_options") == {"include_usage": True}, (
        f"stream_options missing or incorrect for deepseek: {captured_kwargs.get('stream_options')}"
    )


@pytest.mark.asyncio
async def test_anthropic_cache_creation_accounting():
    """Anthropic input_tokens must include cache_creation_input_tokens so cold-cache prompt tokens are not dropped."""
    provider = AnthropicProvider(
        model="claude-3-5-sonnet",
        settings={"llm": {"providers": {"anthropic": {"streaming": {"enabled": False}}}}},
    )

    mock_response = MagicMock()
    mock_block = MagicMock()
    mock_block.type = "tool_use"
    mock_block.input = {"result": "ok"}
    mock_response.content = [mock_block]
    mock_response.stop_reason = "tool_use"
    mock_response.usage = MagicMock()
    mock_response.usage.input_tokens = 50
    mock_response.usage.output_tokens = 200
    mock_response.usage.cache_read_input_tokens = 0
    mock_response.usage.ephemeral_1h_input_tokens = 0
    mock_response.usage.cache_creation_input_tokens = 3500
    mock_response.usage.output_tokens_details = None

    provider.client = MagicMock()
    provider.client.messages.create = AsyncMock(return_value=mock_response)

    saved_logs, fake_get_session = _make_token_capture_session()
    TokenFlushWorkerRuntime.reset()
    with (
        patch("monika.infrastructure.database.db.get_session", fake_get_session),
        patch(
            "monika.infrastructure.llm.rate_limiting.claude_rate_limiter.ClaudeRateLimiter.acquire_session_slot",
            AsyncMock(),
        ),
    ):
        parsed = await provider.classify_json("test prompt", schema={"type": "object"})
        await TokenFlushWorkerRuntime.flush_and_stop()

    assert parsed == {"result": "ok"}
    assert len(saved_logs) == 1
    assert saved_logs[0].input_tokens == 3550
    assert saved_logs[0].cache_creation_tokens == 3500


def test_base_provider_infer_task_role_loose_classify_removed():
    """classify_json must NOT be misattributed to news_classification when task_role is absent."""
    assert BaseLLMClient._infer_task_role(None, "classify_json", None) == "default"
    assert BaseLLMClient._infer_task_role(None, "classify", None) == "default"

    assert BaseLLMClient._infer_task_role(None, "news_classification", None) == "news_classification"
    assert BaseLLMClient._infer_task_role(None, "news_class_worker", None) == "news_classification"


@pytest.mark.asyncio
async def test_typesafe_provider_explicit_task_role_and_latency():
    """TypeSafeProvider OpenRouter decisions path must persist task_role and execution_time_ms."""
    provider = TypeSafeProvider(
        model="openai/gpt-6-luna-decisions",
        api_key="test-or-key",
        settings={"llm": {"typesafe": {"api_key": "test"}}},
        role="stage1_shadow_check",
    )

    mock_http_resp = MagicMock()
    mock_http_resp.status = 200
    mock_http_resp.json = AsyncMock(
        return_value={
            "model": "openai/gpt-6-luna-decisions",
            "answers": {
                "signal": {
                    "type": "choice",
                    "choice": "BUY",
                    "confidence": 0.95,
                    "probabilities": {"BUY": 0.95, "SELL": 0.05},
                }
            },
            "usage": {"input_tokens": 100, "output_tokens": 10},
        }
    )

    post_cm = MagicMock()
    post_cm.__aenter__ = AsyncMock(return_value=mock_http_resp)
    post_cm.__aexit__ = AsyncMock(return_value=False)

    mock_http_session = MagicMock()
    mock_http_session.post = MagicMock(return_value=post_cm)

    mock_factory = MagicMock()
    mock_factory.get_session = AsyncMock(return_value=mock_http_session)

    saved_logs, fake_get_session = _make_token_capture_session()
    TokenFlushWorkerRuntime.reset()
    with (
        patch(
            "monika.infrastructure.providers.typesafe_provider.HttpClientFactory.get_instance",
            return_value=mock_factory,
        ),
        patch("monika.infrastructure.database.db.get_session", fake_get_session),
    ):
        result = await provider.classify_json(
            prompt="test",
            state="test state",
            schema={"type": "object", "properties": {"signal": {"type": "string", "enum": ["BUY", "SELL"]}}},
        )
        await TokenFlushWorkerRuntime.flush_and_stop()

    assert result is not None
    assert result.get("signal") == "BUY"
    assert len(saved_logs) == 1
    assert saved_logs[0].task_role == "stage1_shadow_check"
    assert saved_logs[0].execution_time_ms is not None


@pytest.mark.asyncio
async def test_agent_harness_explicit_task_role_attribution():
    """AgentHarness must explicitly pass task_role to token usage telemetry."""
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop as AgentHarness

    provider = OpenAIProvider(
        model="gpt-4o",
        api_key="test-key",
        role="stage1_fundamental",
        settings={},
    )
    mock_resp = MagicMock()
    mock_resp.usage = MagicMock()
    mock_resp.usage.input_tokens = 100
    mock_resp.usage.output_tokens = 20
    mock_resp.usage.cached_tokens = 10
    mock_resp.usage.prompt_tokens_details = None
    mock_resp.choices = [MagicMock(message=MagicMock(content="Analysis complete.", tool_calls=None))]
    provider.client = MagicMock()
    provider.client.chat.completions.create = AsyncMock(return_value=mock_resp)

    harness = AgentHarness(
        llm_client=provider,
        settings={"harness": {"max_turns": 1}},
    )

    saved_logs, fake_get_session = _make_token_capture_session()
    TokenFlushWorkerRuntime.reset()
    with patch("monika.infrastructure.database.db.get_session", fake_get_session):
        res = await harness.run_agent_from_messages(
            session=None,
            system_prompt="system prompt",
            messages=[{"role": "user", "content": "analyze EURUSD"}],
            stage_name="stage1_fundamental",
            tools=[],
        )
        await TokenFlushWorkerRuntime.flush_and_stop()

    assert res.get("success") is True
    assert len(saved_logs) == 1
    assert saved_logs[0].task_role == "stage1_fundamental"
