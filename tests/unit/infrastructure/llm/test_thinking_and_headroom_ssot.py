"""Reproduction & contract tests for Phase 1a: Thinking Budget & Headroom SSoT."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from monika.core.config.role_profiles import ROLE_CAPABILITY_PROFILES, get_role_capability_profile
from monika.core.telemetry.token_budgeter import TokenBudgetManager
from monika.infrastructure.llm.adaptive_thinking import PerSymbolAdaptiveThinkingAllocator
from monika.infrastructure.providers.base_provider import BaseLLMClient, prepare_provider_call
from monika.infrastructure.providers.capabilities import resolve_effective_max_tokens
from monika.infrastructure.providers.fallback_wrapper import FallbackClientWrapper
from monika.infrastructure.providers.llm_factory import LLMFactory
from monika.infrastructure.providers.openrouter_provider import OpenRouterProvider

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())


def _make_fake_openai_response(text: str = "OK") -> MagicMock:
    msg = SimpleNamespace(content=text, tool_calls=None, reasoning=None, reasoning_details=None)
    choice = SimpleNamespace(message=msg, finish_reason="stop")
    usage = SimpleNamespace(
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        prompt_tokens_details=None,
        completion_tokens_details=None,
    )
    return SimpleNamespace(model="openai/gpt-5.4", choices=[choice], usage=usage)


@pytest.mark.asyncio
async def test_llm_factory_fallback_openrouter_single_headroom_no_inflation() -> None:
    """End-to-end LLMFactory -> FallbackClientWrapper -> OpenRouterProvider must add headroom ONCE."""
    settings = {
        "llm": {
            "providers": {
                "openrouter": {
                    "api_key": "sk-or-test-key",
                    "streaming": {"enabled": False},
                }
            },
            "task_roles": {
                "strategy_analyzer": {
                    "primary": "openai/gpt-5.4",
                    "max_tokens": 4096,
                    "max_tool_turns": 5,
                    "temperature": 0.1,
                    "thinking": {"primary": "high", "openrouter": "high"},
                }
            },
        }
    }
    FallbackClientWrapper._shared_role_slot_cooldowns.pop("strategy_analyzer", None)
    FallbackClientWrapper._shared_role_backoff.pop("strategy_analyzer", None)

    client = LLMFactory(settings).get_client_for_task("strategy_analyzer")
    captured_payloads: list[dict] = []

    async def _fake_openai_sdk_create(**call_kwargs):
        captured_payloads.append(dict(call_kwargs))
        return _make_fake_openai_response("Analyzed")

    class _FakeOpenAIClient:
        def __init__(self, *args, **kwargs):
            self.base_url = kwargs.get("base_url", "https://openrouter.ai/api/v1")
            self.default_headers = kwargs.get("default_headers", {})
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=_fake_openai_sdk_create))

        async def close(self):
            return None

    OpenRouterProvider._client_pool.clear()
    sample_tool = {
        "type": "function",
        "function": {
            "name": "ping",
            "description": "Ping tool",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    }

    from monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter import OpenRouterRateLimiter

    with (
        patch(
            "openai.AsyncOpenAI",
            side_effect=_FakeOpenAIClient,
        ),
        patch.object(
            OpenRouterRateLimiter,
            "try_acquire",
            new=AsyncMock(return_value=True),
        ),
    ):
        gen_out = await client.generate("Analyze EURUSD", system="System")
        assert gen_out == "Analyzed"

        tool_out = await client.run_tool_agent(
            messages=[{"role": "user", "content": "Check EURUSD"}],
            tools=[sample_tool],
            system_prompt="System",
        )
        assert tool_out is not None

    assert len(captured_payloads) == 2
    for payload in captured_payloads:
        sent_max = payload.get("max_tokens") or payload.get("max_completion_tokens")
        assert isinstance(sent_max, int)
        # Base raw_max_tokens=4096 + high thinking budget (8192..10000) <= 14096.
        # Buggy pre-fix code inflated to 24096..44096 due to 2x-4x headroom addition.
        assert 4096 + 8192 <= sent_max <= 4096 + 10000, f"Unexpected inflated max_tokens={sent_max} in {payload}"


@pytest.mark.asyncio
async def test_gemini_provider_factory_single_headroom_no_double_addition() -> None:
    """LLMFactory -> FallbackClientWrapper -> GeminiProvider must not add thinking_budget twice."""
    settings = {
        "llm": {
            "providers": {
                "gemini": {
                    "api_key": "AIza-test-key",
                    "streaming": {"enabled": False},
                }
            },
            "task_roles": {
                "strategy_analyzer": {
                    "primary": "gemini-2.5-pro",
                    "max_tokens": 4096,
                    "max_tool_turns": 5,
                    "temperature": 0.1,
                    "thinking": {"primary": "high", "gemini": "high"},
                }
            },
        }
    }
    FallbackClientWrapper._shared_role_slot_cooldowns.pop("strategy_analyzer", None)
    FallbackClientWrapper._shared_role_backoff.pop("strategy_analyzer", None)

    client = LLMFactory(settings).get_client_for_task("strategy_analyzer")
    captured_max_outputs: list[int] = []

    async def _fake_fetch_with_retry(url, method="POST", json=None, **kwargs):
        if isinstance(json, dict):
            max_out = json.get("generationConfig", {}).get("maxOutputTokens")
            if isinstance(max_out, int):
                captured_max_outputs.append(max_out)
        return {
            "candidates": [{"content": {"parts": [{"text": "Done"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 0},
        }

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    with (
        patch("monika.infrastructure.providers.gemini_provider.fetch_with_retry", _fake_fetch_with_retry),
        patch("monika.infrastructure.providers.gemini_provider.get_session", return_value=mock_session),
        patch(
            "monika.infrastructure.providers.gemini_provider.GeminiRateLimiter.try_acquire",
            new=AsyncMock(return_value=True),
        ),
    ):
        res_gen = await client.generate("Analyze GBPUSD", system="System")
        assert res_gen == "Done"

        res_tool = await client.run_tool_agent(
            messages=[{"role": "user", "content": "Analyze GBPUSD"}],
            tools=[],
            system_prompt="System",
        )
        assert res_tool is not None

    assert len(captured_max_outputs) == 2
    for max_out in captured_max_outputs:
        assert 4096 + 8192 <= max_out <= 4096 + 10000, f"Double-added Gemini maxOutputTokens={max_out}"


def test_prepare_provider_call_derives_thinking_level_from_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """prepare_provider_call must derive thinking_level from quantized_budget instead of hardcoding 'medium'."""
    seen_levels: list[str | None] = []

    def _spy_resolve_effective_max_tokens(*args, **kwargs):
        seen_levels.append(kwargs.get("thinking_level"))
        return 20096

    monkeypatch.setattr(
        "monika.infrastructure.providers.base_provider.resolve_effective_max_tokens",
        _spy_resolve_effective_max_tokens,
    )
    prepare_provider_call(
        provider_name="openrouter",
        model_name="openai/gpt-5.4",
        task_role="strategy_analyzer",
        requested_budget=16000,
        max_tokens=4096,
    )
    assert seen_levels == ["xhigh"]


def test_unified_effort_to_budget_ssot_consistency() -> None:
    """Capabilities, OpenRouter, OpenAI, LLMFactory, and FallbackWrapper must agree on effort budgets."""
    from monika.infrastructure.providers.capabilities import (
        EFFORT_TO_BUDGET,
        budget_to_thinking_level,
        effort_to_thinking_budget,
    )

    assert EFFORT_TO_BUDGET["none"] == 0
    assert EFFORT_TO_BUDGET["minimal"] == 1024
    assert EFFORT_TO_BUDGET["low"] == 2048
    assert EFFORT_TO_BUDGET["medium"] == 4096
    assert EFFORT_TO_BUDGET["high"] == 8192
    assert EFFORT_TO_BUDGET["xhigh"] == 16384
    assert EFFORT_TO_BUDGET["max"] == 32768
    assert EFFORT_TO_BUDGET["max"] > EFFORT_TO_BUDGET["xhigh"]
    assert effort_to_thinking_budget("high") == 8192
    assert effort_to_thinking_budget("high", quantized=True) == 10000
    assert effort_to_thinking_budget("xhigh", quantized=True) == 16000
    assert effort_to_thinking_budget("max", quantized=True) == 32000
    assert budget_to_thinking_level(0) == "none"
    assert budget_to_thinking_level(1024) == "minimal"
    assert budget_to_thinking_level(4096) == "medium"
    assert budget_to_thinking_level(8192) == "high"
    assert budget_to_thinking_level(10000) == "high"
    assert budget_to_thinking_level(16000) == "xhigh"
    assert budget_to_thinking_level(16384) == "xhigh"
    assert budget_to_thinking_level(32000) == "max"
    assert budget_to_thinking_level(32768) == "max"

    from monika.infrastructure.llm.adaptive_thinking import QuantizedThinkingAllocator, resolve_turn_thinking_budget

    assert QuantizedThinkingAllocator.BUCKETS["XHIGH"] == 16000
    assert QuantizedThinkingAllocator.BUCKETS["MAX"] == 32000
    assert QuantizedThinkingAllocator.BUCKETS["MAX"] > QuantizedThinkingAllocator.BUCKETS["XHIGH"]
    assert QuantizedThinkingAllocator.quantize(16384) == 16000
    assert QuantizedThinkingAllocator.quantize(32768) == 32000
    assert (
        resolve_turn_thinking_budget(
            turn=3,
            called_tools={"get_macro_rates", "get_macro_sentiment"},
            base_thinking="max",
            is_agentic=True,
        )
        == 32000
    )
    assert (
        resolve_turn_thinking_budget(
            turn=3,
            called_tools={"get_macro_rates", "get_macro_sentiment"},
            base_thinking="xhigh",
            is_agentic=True,
        )
        == 16000
    )

    # Calling resolve_effective_max_tokens with max_tokens_includes_thinking=True is idempotent.
    assert (
        resolve_effective_max_tokens(
            model_name="openai/gpt-5.4",
            provider_name="openrouter",
            requested_max_tokens=14096,
            thinking_budget=10000,
            thinking_level="high",
            max_tokens_includes_thinking=True,
        )
        == 14096
    )


def test_analytical_verifiers_have_reasoning_and_settings_example_synced() -> None:
    """Analytical verifiers need lean 1024 reasoning; summarization stays zero-thinking."""
    zero_roles = set(PerSymbolAdaptiveThinkingAllocator.ZERO_THINKING_ROLES)
    for analytical_role in ("adjudication_verifier", "fundamental_verifier", "news_digest_verifier"):
        assert analytical_role not in zero_roles
        profile = get_role_capability_profile(analytical_role)
        assert profile.default_thinking_budget == 1024
        prep = prepare_provider_call("openrouter", "openai/gpt-5.4", task_role=analytical_role)
        assert prep.thinking_enabled is True
        assert prep.thinking_budget == 1024

    for summary_role in ("summarizer", "context_compaction"):
        assert summary_role in zero_roles
        assert ROLE_CAPABILITY_PROFILES[summary_role].default_thinking_budget == 0

    example_cfg = yaml.safe_load((REPO_ROOT / "config" / "settings.example.yaml").read_text(encoding="utf-8"))
    roles_cfg = example_cfg["llm"]["task_roles"]
    for analytical_role in ("adjudication_verifier", "fundamental_verifier", "news_digest_verifier"):
        rcfg = roles_cfg[analytical_role]
        assert int(rcfg["max_tokens"]) >= 4096
        assert any(v != "none" for v in (rcfg.get("thinking") or {}).values())
    assert isinstance(roles_cfg["stage1_shadow_check"].get("max_tool_turns"), int)
    assert isinstance(roles_cfg["macro_chronicle_curator"].get("max_tool_turns"), int)


class _DummyTokenClient(BaseLLMClient):
    async def generate(self, prompt: str, system: str = "", **kwargs):
        return ""

    async def classify_json(self, prompt: str, system_prompt=None, schema=None, **kwargs):
        return {}

    async def run_tool_agent(self, messages, tools, system_prompt, tool_choice=None, **kwargs):
        return None


def test_max_vs_xhigh_propagation_across_providers() -> None:
    """Ensure every provider keeps max strictly above xhigh without invalid downgrades."""
    from monika.infrastructure.providers.anthropic_provider import AnthropicProvider
    from monika.infrastructure.providers.capabilities import map_effort_for_model
    from monika.infrastructure.providers.gemini_provider import GeminiProvider
    from monika.infrastructure.providers.openai_provider import OpenAIProvider

    ant = AnthropicProvider(model="claude-opus-5", thinking_level="max", api_key="sk-ant-test")
    assert ant.THINKING_BUDGETS["max"] > ant.THINKING_BUDGETS["xhigh"]
    ant.set_thinking_budget(32000)
    assert ant.thinking_level == "max"
    ant.set_thinking_budget(16000)
    assert ant.thinking_level == "xhigh"

    gem_pro = GeminiProvider(model="gemini-2.5-pro-exp-03-25", thinking_level="max", api_key="AIzaTest")
    assert gem_pro._thinking_budgets["max"] > gem_pro._thinking_budgets["xhigh"]
    assert gem_pro._build_thinking_config()["thinkingBudget"] == 32768
    gem_flash = GeminiProvider(model="gemini-2.5-flash", thinking_level="max", api_key="AIzaTest")
    assert gem_flash._build_thinking_config()["thinkingBudget"] == 24576
    gem_pro.set_thinking_budget(16000)
    assert gem_pro.thinking_level == "xhigh"
    assert gem_pro._build_thinking_config()["thinkingBudget"] == 16000
    gem_v3 = GeminiProvider(model="gemini-3.1-pro-preview", thinking_level="max", api_key="AIzaTest")
    assert gem_v3.thinking_budget == 32768
    assert gem_v3._build_thinking_config()["thinkingLevel"] == "HIGH"

    assert map_effort_for_model("xhigh", model_name="claude-sonnet-5", provider_name="openrouter") == "xhigh"
    assert map_effort_for_model("max", model_name="claude-sonnet-5", provider_name="openrouter") == "max"
    assert map_effort_for_model("xhigh", model_name="gpt-5.4", provider_name="openai") == "xhigh"
    assert map_effort_for_model("max", model_name="gpt-5.4", provider_name="openai") == "xhigh"

    oai = OpenAIProvider(model="gpt-5.4", thinking_level="max", api_key="sk-test", settings={})
    oai.set_thinking_budget(32000)
    assert oai.thinking_level == "max"
    oai.set_thinking_budget(16000)
    assert oai.thinking_level == "xhigh"


@pytest.mark.asyncio
async def test_token_budgeter_general_bucket_no_double_count_and_base_client_wiring() -> None:
    """TokenBudgetManager separates general work from reserve, avoids overflow double-count, and logs live usage."""
    TokenBudgetManager.reset()
    try:
        mgr = TokenBudgetManager.get_instance({"llm": {"daily_token_budget": 10000}})
        # Stage 1 quota = 2000; reserve = 1000
        assert mgr.get_quota("stage1") == 2000
        assert mgr.get_quota("reserve") == 1000

        # Non-trading subsystems ('coding', 'general', 'chat', 'research') must go to 'general', NOT 'reserve'.
        mgr.record_usage("coding", prompt_tokens=400, completion_tokens=100)
        summary = mgr.get_budget_summary()
        assert summary["subsystems"]["reserve"]["spent"] == 0
        assert summary["subsystems"]["general"]["spent"] == 500

        # Overflow stage1 by 400 (spent=2400, quota=2000 -> reserve spent=400, reserve remaining=600).
        mgr.record_usage("stage1", prompt_tokens=2000, completion_tokens=400)
        summary = mgr.get_budget_summary()
        assert summary["subsystems"]["reserve"]["spent"] == 400

        # Requesting 500 more tokens on already-overflowed stage1 needs only 500 from remaining 600 reserve -> True!
        assert mgr.can_spend("stage1", 500) is True
        # Requesting 700 more tokens exceeds remaining 600 reserve -> False!
        assert mgr.can_spend("stage1", 700) is False

        # BaseLLMClient._save_token_usage must feed TokenBudgetManager live.
        client = _DummyTokenClient(model="openai/gpt-5.4", role="coding_agent")
        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        await client._save_token_usage(
            model_name="openai/gpt-5.4",
            task_name="generate",
            input_tokens=300,
            output_tokens=200,
            subsystem="coding",
            session=mock_session,
        )
        updated = mgr.get_budget_summary()
        assert updated["subsystems"]["general"]["spent"] == 1000
        assert updated["subsystems"]["reserve"]["spent"] == 400
        mgr.record_usage("research", prompt_tokens=1200, completion_tokens=300)
        assert mgr.get_budget_summary()["subsystems"]["reserve"]["spent"] == 400
    finally:
        TokenBudgetManager.reset()
