"""Reproduction and contract tests for Commit 0b (W-05 & W-06 provider contracts)."""

from __future__ import annotations

import inspect
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.infrastructure.database.models import TokenUsageLog
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.providers.anthropic import AnthropicProvider
from monika.infrastructure.providers.base.token_flush import TokenFlushWorkerRuntime
from monika.infrastructure.providers.base_provider import BaseLLMClient
from monika.infrastructure.providers.claude_agent_provider import ClaudeAgentProvider
from monika.infrastructure.providers.codex_provider import CodexProvider
from monika.infrastructure.providers.failover import FallbackClientWrapper
from monika.infrastructure.providers.gemini_provider import GeminiProvider
from monika.infrastructure.providers.groq_provider import GroqProvider
from monika.infrastructure.providers.ollama_provider import OllamaProvider
from monika.infrastructure.providers.openai_chat import OpenAIChatMixin
from monika.infrastructure.providers.openai_provider import OpenAIProvider
from monika.infrastructure.providers.opencode.client import OpenCodeProvider
from monika.infrastructure.providers.openrouter import OpenRouterProvider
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


def test_all_providers_run_tool_agent_accepts_kwargs() -> None:
    """Every provider run_tool_agent must accept **kwargs to avoid silently dropping runtime budgets."""
    providers = [
        BaseLLMClient,
        OpenAIChatMixin,
        OpenAIProvider,
        OpenRouterProvider,
        GroqProvider,
        OllamaProvider,
        AnthropicProvider,
        GeminiProvider,
        CodexProvider,
        OpenCodeProvider,
        ClaudeAgentProvider,
        FallbackClientWrapper,
        TypeSafeProvider,
    ]
    for cls in providers:
        sig = inspect.signature(cls.run_tool_agent)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        assert has_var_kw, f"{cls.__name__}.run_tool_agent must accept **kwargs"


@pytest.mark.asyncio
async def test_openai_run_tool_agent_applies_max_tokens_temperature_and_drops_unknown_meta() -> None:
    """OpenAIProvider.run_tool_agent honours max_tokens/temperature overrides without leaking metadata kwargs."""
    provider = OpenAIProvider(model="gpt-4o", api_key="test-key", max_tokens=8192, temperature=0.7, settings={})
    provider.client = MagicMock()
    captured: dict = {}

    async def _fake_create(**kwargs):
        captured.update(kwargs)
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = "ok"
        resp.choices[0].message.tool_calls = None
        resp.usage = None
        return resp

    provider.client.chat.completions.create = AsyncMock(side_effect=_fake_create)
    await provider.run_tool_agent(
        messages=[{"role": "user", "content": "hi"}],
        tools=[],
        system_prompt="sys",
        max_tokens=1536,
        temperature=0.15,
        task_role="coding_agent",
        stage_name="unit_test",
    )

    assert captured.get("max_tokens") == 1536
    assert captured.get("temperature") == 0.15
    assert "task_role" not in captured
    assert "stage_name" not in captured


@pytest.mark.asyncio
async def test_openrouter_and_groq_run_tool_agent_forward_kwargs() -> None:
    """OpenRouterProvider and GroqProvider forward max_tokens and temperature to chat completions."""
    OpenRouterProvider.reset_cooldowns()
    OpenRouterProvider._client_pool.clear()
    GroqProvider._key_cooldowns.clear()
    GroqProvider._client_pool.clear()

    captured_or: dict = {}

    async def _fake_create_or(**kwargs):
        captured_or.update(kwargs)
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = "ok"
        resp.choices[0].message.tool_calls = None
        resp.usage = None
        return resp

    mock_or_sdk = MagicMock()
    mock_or_sdk.chat.completions.create = AsyncMock(side_effect=_fake_create_or)

    with (
        patch("openai.AsyncOpenAI", return_value=mock_or_sdk),
        patch(
            "monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter.OpenRouterRateLimiter.try_acquire",
            new=AsyncMock(return_value=True),
        ),
    ):
        or_prov = OpenRouterProvider(model="deepseek/deepseek-chat", api_key="sk-or-test", max_tokens=8192, settings={})
        await or_prov.run_tool_agent(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            system_prompt="sys",
            max_tokens=2048,
            temperature=0.12,
        )

    assert captured_or.get("max_tokens") == 2048
    assert captured_or.get("temperature") == 0.12

    captured_groq: dict = {}

    async def _fake_create_groq(**kwargs):
        captured_groq.update(kwargs)
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = "ok"
        resp.choices[0].message.tool_calls = None
        resp.usage = None
        return resp

    mock_groq_sdk = MagicMock()
    mock_groq_sdk.chat.completions.create = AsyncMock(side_effect=_fake_create_groq)

    with (
        patch("openai.AsyncOpenAI", return_value=mock_groq_sdk),
        patch(
            "monika.infrastructure.llm.rate_limiting.groq_rate_limiter.GroqRateLimiter.try_acquire",
            new=AsyncMock(return_value=True),
        ),
    ):
        groq_prov = GroqProvider(model="qwen/qwen3.8-27b", api_key="gsk-test", max_tokens=8192, settings={})
        groq_prov._api_keys = ["gsk-test"]
        await groq_prov.run_tool_agent(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            system_prompt="sys",
            max_tokens=2048,
            temperature=0.18,
        )

    assert captured_groq.get("max_completion_tokens") == 2048
    assert captured_groq.get("temperature") == 0.18


@pytest.mark.asyncio
async def test_anthropic_and_gemini_run_tool_agent_apply_kwargs() -> None:
    """AnthropicProvider and GeminiProvider honour per-call max_tokens and temperature in run_tool_agent."""
    anth = AnthropicProvider(model="claude-sonnet-4-6", api_key="sk-ant-test", max_tokens=8192, settings={})
    anth.client = MagicMock()
    anth_msg = MagicMock(content=[MagicMock(type="text", text="ok")], stop_reason="end_turn", usage=None)
    anth.client.messages.create = AsyncMock(return_value=anth_msg)

    with patch(
        "monika.infrastructure.llm.rate_limiting.claude_rate_limiter.ClaudeRateLimiter.acquire_session_slot",
        new=AsyncMock(),
    ):
        await anth.run_tool_agent(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            system_prompt="sys",
            max_tokens=3072,
            temperature=0.22,
            thinking_level="none",
            task_role="coding_agent",
        )

    anth_kwargs = anth.client.messages.create.call_args.kwargs
    assert anth_kwargs.get("max_tokens") == 3072
    assert anth_kwargs.get("temperature") == 0.22
    assert "task_role" not in anth_kwargs

    GeminiProvider.clear_cooldowns()
    gem = GeminiProvider(
        model="gemini-3.5-flash-lite",
        max_tokens=16384,
        free_api_keys=["gem-test"],
        settings={"llm": {"providers": {"gemini": {"streaming": {"enabled": False}}}}},
    )
    captured_gem: dict = {}

    async def _fake_fetch(*args, **kwargs):
        captured_gem.update(kwargs.get("json", {}))
        return {
            "candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
        }

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    _, fake_get_session = _make_token_capture_session()
    TokenFlushWorkerRuntime.reset()
    with (
        patch("monika.infrastructure.providers.gemini_provider.get_session", return_value=mock_session),
        patch(
            "monika.infrastructure.providers.gemini_provider.GeminiRateLimiter.try_acquire",
            new=AsyncMock(return_value=True),
        ),
        patch("monika.infrastructure.providers.gemini_provider.fetch_with_retry", side_effect=_fake_fetch),
        patch("monika.infrastructure.database.db.get_session", fake_get_session),
    ):
        await gem.run_tool_agent(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            system_prompt="sys",
            max_tokens=2048,
            temperature=0.25,
            thinking_level="none",
        )
        await TokenFlushWorkerRuntime.flush_and_stop()

    gen_cfg = captured_gem.get("generationConfig", {})
    assert gen_cfg.get("maxOutputTokens") == 2048
    assert gen_cfg.get("temperature") == 0.25


@pytest.mark.asyncio
async def test_codex_forwards_thinking_level_without_sending_disallowed_params() -> None:
    """CodexProvider forwards thinking_level override while omitting keys rejected by ChatGPT Codex backend."""
    codex = CodexProvider(
        model="gpt-5.3-codex", api_key="header.payload.sig", account_id="acct-1", thinking_level="high"
    )
    captured_payload: dict = {}

    async def _fake_exec(*, url, headers, payload, stream_config, model_name, touch_callback, on_delta):
        captured_payload.update(payload)
        return MagicMock(text="ok", thinking_text="", reasoning_items=[], tool_calls=[], usage={}), MagicMock(
            input_tokens=10, output_tokens=5, thinking_tokens=0, cached_tokens=0, finish_reason="stop"
        )

    _, fake_get_session = _make_token_capture_session()
    TokenFlushWorkerRuntime.reset()
    with (
        patch("monika.infrastructure.providers.codex_provider.execute_responses_request", side_effect=_fake_exec),
        patch("monika.infrastructure.database.db.get_session", fake_get_session),
    ):
        await codex.generate("ping", thinking_level="low", temperature=0.1, max_tokens=2048)
        await TokenFlushWorkerRuntime.flush_and_stop()

    assert captured_payload.get("reasoning", {}).get("effort") == "low"
    assert "temperature" not in captured_payload
    assert "max_output_tokens" not in captured_payload


@pytest.mark.asyncio
async def test_openrouter_set_thinking_budget_syncs_downward_and_caps_free_tokens() -> None:
    """Lowering thinking budget synchronizes reasoning.effort downward and free models never force 65536."""
    OpenRouterProvider.reset_cooldowns()
    OpenRouterProvider._client_pool.clear()
    captured_calls: list[dict] = []

    async def _fake_create(**kwargs):
        captured_calls.append(kwargs)
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = "ok"
        resp.choices[0].message.tool_calls = None
        resp.usage = None
        return resp

    mock_sdk = MagicMock()
    mock_sdk.chat.completions.create = AsyncMock(side_effect=_fake_create)

    with (
        patch("openai.AsyncOpenAI", return_value=mock_sdk),
        patch(
            "monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter.OpenRouterRateLimiter.try_acquire",
            new=AsyncMock(return_value=True),
        ),
    ):
        provider = OpenRouterProvider(model="glm-5.2:free", thinking_level="high", api_key="sk-or-test", settings={})
        provider.set_thinking_budget(2048)
        assert provider.thinking_level == "low"
        await provider.run_tool_agent(messages=[{"role": "user", "content": "hi"}], tools=[], system_prompt="sys")

        provider_high = OpenRouterProvider(
            model="glm-5.2:free", thinking_level="high", api_key="sk-or-test", settings={}
        )
        await provider_high.run_tool_agent(messages=[{"role": "user", "content": "hi"}], tools=[], system_prompt="sys")

    assert captured_calls[0]["extra_body"]["reasoning"] == {"effort": "low"}
    assert captured_calls[1]["max_tokens"] <= 32768
    assert captured_calls[1]["max_tokens"] != 65536


@pytest.mark.asyncio
async def test_openrouter_transient_and_billing_errors_raise_for_failover() -> None:
    """OpenRouterProvider raises typed RateLimitError/APIStatusError on 429/503/402 so FallbackClientWrapper fails over."""
    err_503 = Exception("Error code: 503 - {'error': {'message': 'Service Unavailable', 'code': 503}}")

    with patch.dict("os.environ", {"OPENROUTER_API_KEYS": "sk-or-free-1"}, clear=True):
        OpenRouterProvider.reset_cooldowns()
        OpenRouterProvider._client_pool.clear()
        mock_client = MagicMock()
        mock_client.chat.completions.create = AsyncMock(side_effect=err_503)

        with (
            patch("openai.AsyncOpenAI", return_value=mock_client),
            patch(
                "monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter.OpenRouterRateLimiter.try_acquire",
                new=AsyncMock(return_value=True),
            ),
        ):
            provider = OpenRouterProvider(model="z-ai/glm-5.2:free")
            with pytest.raises((RateLimitError, APIStatusError)):
                await provider.generate("hello")

            with pytest.raises((RateLimitError, APIStatusError)):
                await provider.generate_content("sys", "user")

            with pytest.raises((RateLimitError, APIStatusError)):
                await provider.classify_json("hello", schema={"type": "object"})

        OpenRouterProvider.reset_cooldowns()


@pytest.mark.asyncio
async def test_gemini_max_tokens_does_not_rotate_global_api_key(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    """finishReason=MAX_TOKENS must never rotate global GeminiProvider._key_index."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    mock_limiter_instance = AsyncMock()
    mock_limiter_instance.try_acquire.return_value = True

    resp_truncated = {
        "candidates": [{"content": {"parts": [{"text": "truncated"}]}, "finishReason": "MAX_TOKENS"}],
        "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 128},
    }

    _, fake_get_session = _make_token_capture_session()
    TokenFlushWorkerRuntime.reset()
    GeminiProvider.clear_cooldowns()
    with (
        patch.dict("os.environ", {"GEMINI_API_KEYS": "key-a,key-b"}, clear=False),
        patch(
            "monika.infrastructure.providers.gemini_provider.fetch_with_retry",
            new=AsyncMock(return_value=resp_truncated),
        ),
        patch("monika.infrastructure.providers.gemini_provider.GeminiRateLimiter", return_value=mock_limiter_instance),
        patch("monika.infrastructure.database.db.get_session", fake_get_session),
    ):
        GeminiProvider._key_index = 0
        provider = GeminiProvider(model="gemini-3.5-flash-lite", max_tokens=4096, thinking_level="none", settings={})
        await provider.run_tool_agent(messages=[{"role": "user", "content": "hi"}], tools=[], system_prompt="sys")
        await TokenFlushWorkerRuntime.flush_and_stop()
        assert GeminiProvider._key_index == 0


@pytest.mark.asyncio
async def test_base_generate_text_accepts_task_role_and_fails_loud_on_empty() -> None:
    """BaseLLMClient.generate_text forwards task_role and raises RuntimeError instead of returning ERROR string."""

    class _DummyClient(BaseLLMClient):
        def __init__(self):
            super().__init__(model="dummy-model")
            self.last_call: dict = {}

        async def generate(self, prompt: str, system: str = "", temperature=None, max_tokens=None, **kwargs):
            self.last_call = {"prompt": prompt, "system": system, **kwargs}
            return None if prompt == "fail" else "valid summary"

        async def classify_json(
            self, prompt: str, system_prompt=None, schema=None, temperature=None, max_tokens=None, **kwargs
        ):
            return None

        async def run_tool_agent(self, messages, tools, system_prompt, tool_choice=None, **kwargs):
            return MagicMock()

    client = _DummyClient()
    res = await client.generate_text("ok", task_role="report_synthesizer")
    assert res == "valid summary"
    assert client.last_call.get("task_role") == "report_synthesizer"

    with pytest.raises(RuntimeError):
        await client.generate_text("fail", task_role="report_synthesizer")


@pytest.mark.asyncio
async def test_fallback_wrapper_run_tool_agent_forwards_kwargs_to_openai_and_openrouter() -> None:
    """FallbackClientWrapper.run_tool_agent forwards max_tokens and temperature to OpenAI and OpenRouter slots."""
    from monika.infrastructure.providers.llm_factory import LLMFactory

    OpenRouterProvider.reset_cooldowns()
    OpenRouterProvider._client_pool.clear()

    settings = {
        "llm": {
            "providers": {
                "openai": {"enabled": True, "streaming": {"enabled": False}},
                "openrouter": {"enabled": True, "streaming": {"enabled": False}},
            }
        }
    }
    factory = LLMFactory(settings)

    captured_openai: dict = {}

    async def _fake_openai_create(**kwargs):
        captured_openai.update(kwargs)
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = "ok"
        resp.choices[0].message.tool_calls = None
        resp.usage = None
        return resp

    mock_openai_sdk = MagicMock()
    mock_openai_sdk.chat.completions.create = AsyncMock(side_effect=_fake_openai_create)

    with (
        patch.dict("os.environ", {"OPENAI_API_KEY": "sk-test", "OPENROUTER_API_KEY": "sk-or-test"}),
        patch("openai.AsyncOpenAI", return_value=mock_openai_sdk),
    ):
        wrapper_openai = FallbackClientWrapper(
            factory=factory,
            primary="gpt-4o",
            fallbacks=[],
            role_config={"primary": "gpt-4o", "max_tokens": 8192},
            task_role="coding_agent",
        )
        await wrapper_openai.run_tool_agent(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            system_prompt="sys",
            max_tokens=1536,
            temperature=0.15,
        )

    assert captured_openai.get("max_tokens") == 1536
    assert captured_openai.get("temperature") == 0.15

    captured_or: dict = {}

    async def _fake_or_create(**kwargs):
        captured_or.update(kwargs)
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = "ok"
        resp.choices[0].message.tool_calls = None
        resp.usage = None
        return resp

    mock_or_sdk = MagicMock()
    mock_or_sdk.chat.completions.create = AsyncMock(side_effect=_fake_or_create)

    with (
        patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-or-test", "DEEPSEEK_API_KEY": "sk-ds-test"}),
        patch("openai.AsyncOpenAI", return_value=mock_or_sdk),
        patch(
            "monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter.OpenRouterRateLimiter.try_acquire",
            new=AsyncMock(return_value=True),
        ),
    ):
        wrapper_or = FallbackClientWrapper(
            factory=factory,
            primary="deepseek/deepseek-chat",
            fallbacks=[],
            role_config={"primary": "deepseek/deepseek-chat", "max_tokens": 8192},
            task_role="coding_agent",
        )
        await wrapper_or.run_tool_agent(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            system_prompt="sys",
            max_tokens=1536,
            temperature=0.15,
        )

    assert captured_or.get("max_tokens") == 1536
    assert captured_or.get("temperature") == 0.15
