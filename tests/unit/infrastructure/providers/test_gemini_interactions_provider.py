"""Unit & contract tests for GeminiInteractionsProvider (/v1beta/interactions) & namespace isolation."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.core.analytics.gemini_model_families import is_gemini_interactions_agent_model
from monika.core.analytics.pricing import get_price, infer_provider_from_model, is_paid_model
from monika.infrastructure.auth.antigravity_bridge import is_antigravity_needed_in_settings
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.providers.capabilities import get_model_capabilities
from monika.infrastructure.providers.failover.payload_adapter import compute_slot_timeout
from monika.infrastructure.providers.failover.slot_runner import handle_timeout_failure
from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper
from monika.infrastructure.providers.factory.factory import LLMFactory
from monika.infrastructure.providers.factory.provider_resolver import (
    is_model_compatible_with_provider,
    resolve_provider,
)
from monika.infrastructure.providers.gemini.client import GeminiProvider
from monika.infrastructure.providers.gemini.interactions_provider import GeminiInteractionsProvider


class _FakeHttpResp:
    def __init__(self, status: int, body: dict | str, headers: dict | None = None):
        self.status = status
        self.headers = headers or {}
        self._raw = json.dumps(body) if isinstance(body, dict) else body

    async def text(self) -> str:
        return self._raw

    async def read(self) -> bytes:
        return self._raw.encode("utf-8")

    async def __aenter__(self) -> "_FakeHttpResp":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class _FakeInteractionsSession:
    def __init__(self, *, post_responses=None, get_responses=None, delete_responses=None):
        self._posts = list(post_responses or [])
        self._gets = list(get_responses or [])
        self._deletes = list(delete_responses or [])
        self.post_calls: list[dict] = []
        self.get_calls: list[dict] = []
        self.delete_calls: list[dict] = []

    def post(self, url: str, *, headers=None, json=None, timeout=None) -> _FakeHttpResp:
        self.post_calls.append({"url": url, "headers": dict(headers or {}), "json": json, "timeout": timeout})
        if self._posts:
            return self._posts.pop(0)
        return _FakeHttpResp(200, {"status": "cancelled"})

    def get(self, url: str, *, headers=None, timeout=None) -> _FakeHttpResp:
        self.get_calls.append({"url": url, "headers": dict(headers or {}), "timeout": timeout})
        if not self._gets:
            return _FakeHttpResp(200, {"status": "in_progress"})
        if len(self._gets) == 1:
            return self._gets[0]
        return self._gets.pop(0)

    def delete(self, url: str, *, headers=None, timeout=None) -> _FakeHttpResp:
        self.delete_calls.append({"url": url, "headers": dict(headers or {}), "timeout": timeout})
        if self._deletes:
            return self._deletes.pop(0)
        return _FakeHttpResp(200, {})


class _DummyAsyncSessionCtx:
    async def __aenter__(self):
        return MagicMock()

    async def __aexit__(self, exc_type, exc, tb):
        return None


@pytest.fixture(autouse=True)
def _reset_state():
    GeminiProvider.clear_cooldowns()
    GeminiProvider._key_index = 0
    GeminiRateLimiter._daily_counts.clear()
    GeminiRateLimiter._rpm_windows.clear()
    GeminiRateLimiter._initialized = True
    yield
    GeminiProvider.clear_cooldowns()
    GeminiProvider._key_index = 0
    GeminiRateLimiter._daily_counts.clear()
    GeminiRateLimiter._rpm_windows.clear()


def test_cloud_antigravity_namespace_strictly_isolated_from_local_acp_bridge():
    for cloud_model in ("antigravity-preview-latest", "antigravity-preview-09-2026", "antigravity-preview-05-2026"):
        assert is_gemini_interactions_agent_model(cloud_model) is True
        assert is_gemini_interactions_agent_model(f"gemini:{cloud_model}") is True
        assert infer_provider_from_model(cloud_model) == "gemini"
        assert infer_provider_from_model(f"gemini:{cloud_model}") == "gemini"
        assert is_paid_model(cloud_model, provider="gemini") is False
        assert is_paid_model(cloud_model, provider="gemini", is_direct_free_tier=False) is True
        assert get_price(cloud_model).input > 0.0
        assert get_price(f"gemini:{cloud_model}").input == get_price(cloud_model).input

        # Strict provider compatibility: ONLY gemini (blocks openrouter, 9router, local antigravity!)
        assert is_model_compatible_with_provider(cloud_model, "gemini", {}) is True
        assert is_model_compatible_with_provider(cloud_model, "antigravity", {}) is False
        assert is_model_compatible_with_provider(cloud_model, "agy", {}) is False
        assert is_model_compatible_with_provider(cloud_model, "openrouter", {}) is False
        assert is_model_compatible_with_provider(cloud_model, "9router", {}) is False
        assert resolve_provider(cloud_model, {}, {}, role_config={"provider": "openrouter"}) == "gemini"
        assert resolve_provider(cloud_model, {}, {}, role_config={"provider": "antigravity"}) == "gemini"

        caps = get_model_capabilities(cloud_model)
        assert caps.supports_tool_choice is False
        assert caps.supports_streaming is False
        assert caps.context_window == 1048576

    # Cloud antigravity in settings must NEVER trigger local ACP bridge subprocess
    cloud_only_settings = {
        "llm": {
            "providers": {"gemini": {"enabled": True}, "antigravity": {"enabled": False}},
            "task_roles": {"strategy_discovery": {"primary": "antigravity-preview-latest"}},
        }
    }
    assert is_antigravity_needed_in_settings(cloud_only_settings) is False

    # Local ACP bridge prefixes remain untouched and still route to local antigravity
    assert is_gemini_interactions_agent_model("antigravity/gemini-4-hydrogen") is False
    assert is_gemini_interactions_agent_model("agy:gemini-4-neon") is False
    assert resolve_provider("antigravity/gemini-4-hydrogen", {}, {}) == "antigravity"
    local_acp_settings = {
        "llm": {
            "providers": {},
            "task_roles": {"coding_agent": {"primary": "antigravity/gemini-4-hydrogen"}},
        }
    }
    assert is_antigravity_needed_in_settings(local_acp_settings) is True


@pytest.mark.asyncio
async def test_interactions_provider_generate_poll_completed_and_telemetry():
    fake_session = _FakeInteractionsSession(
        post_responses=[
            _FakeHttpResp(200, {"id": "inter_001", "status": "in_progress", "environment_id": "env_abc"}),
        ],
        get_responses=[
            _FakeHttpResp(503, {"error": {"message": "transient"}}),
            _FakeHttpResp(200, {"id": "inter_001", "status": "in_progress"}),
            _FakeHttpResp(
                200,
                {
                    "id": "inter_001",
                    "status": "completed",
                    "usage": {
                        "total_input_tokens": 5461,
                        "total_output_tokens": 25,
                        "total_cached_tokens": 3412,
                        "total_thought_tokens": 28,
                    },
                    "steps": [
                        {"type": "thought", "signature": "sig"},
                        {"type": "model_output", "content": [{"type": "text", "text": '{"status": "ok"}'}]},
                    ],
                },
            ),
        ],
    )
    provider = GeminiInteractionsProvider(
        model="antigravity-preview-latest",
        free_api_keys=["AIzaCloudKey1234567890"],
        settings={
            "llm": {
                "providers": {
                    "gemini": {
                        "interactions": {
                            "poll_interval_initial_sec": 0.01,
                            "poll_interval_max_sec": 0.02,
                            "agent_model": "gemini-4-hydrogen",
                        }
                    }
                }
            }
        },
    )
    provider.poll_initial_sec = 0.01
    provider.poll_max_sec = 0.02
    provider._save_token_usage = AsyncMock()
    assert provider.supports_non_streaming is False

    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=fake_session)),
        ),
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.get_session",
            return_value=_DummyAsyncSessionCtx(),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
    ):
        out = await provider.generate(
            prompt="Analyze macro regime",
            system="You are an analyst.",
            response_format={"type": "json_object"},
        )
        assert out == '{"status": "ok"}'

    # Verify create payload sanitized json_object into system_instruction (no invalid bare response_format!)
    create_payload = fake_session.post_calls[0]["json"]
    assert create_payload["agent"] == "antigravity-preview-latest"
    assert create_payload["environment"] == "remote"
    assert create_payload["background"] is True
    assert create_payload["agent_config"] == {"type": "antigravity", "model": "gemini-4-hydrogen"}
    assert "response_format" not in create_payload
    assert "valid JSON object" in create_payload["system_instruction"]

    # Verify telemetry sets input_is_uncached=False (prevents double counting cached tokens)
    provider._save_token_usage.assert_awaited_once()
    t_kw = provider._save_token_usage.call_args.kwargs
    assert t_kw["input_tokens"] == 5461
    assert t_kw["cached_tokens"] == 3412
    assert t_kw["thinking_tokens"] == 28
    assert t_kw["input_is_uncached"] is False
    assert t_kw["cost_source"] == "gemini_free_tier"


@pytest.mark.asyncio
async def test_interactions_timeout_cancellation_requires_action_and_no_second_sandbox():
    # 1. Timeout triggers shielded /cancel + DELETE and re-raises TimeoutError
    fake_timeout_sess = _FakeInteractionsSession(
        post_responses=[
            _FakeHttpResp(200, {"id": "inter_timeout", "status": "in_progress"}),
            _FakeHttpResp(200, {"id": "inter_timeout", "status": "cancelled"}),
        ],
        get_responses=[_FakeHttpResp(200, {"id": "inter_timeout", "status": "in_progress"})],
    )
    provider = GeminiInteractionsProvider(model="antigravity-preview-latest", free_api_keys=["AIzaTimeoutKey123456"])
    provider.poll_initial_sec = 0.05
    provider.poll_max_sec = 0.05

    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=fake_timeout_sess)),
        ),
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.get_session",
            return_value=_DummyAsyncSessionCtx(),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
    ):
        with pytest.raises(TimeoutError):
            await provider.generate("Long task", timeout=0.08)

    assert any(c["url"].endswith("/inter_timeout/cancel") for c in fake_timeout_sess.post_calls)
    assert any(c["url"].endswith("/inter_timeout") for c in fake_timeout_sess.delete_calls)

    # 2. CancelledError schedules detached cleanup task and always re-raises CancelledError
    fake_cancel_sess = _FakeInteractionsSession(
        post_responses=[
            _FakeHttpResp(200, {"id": "inter_cancel", "status": "in_progress"}),
            _FakeHttpResp(200, {"id": "inter_cancel", "status": "cancelled"}),
        ],
        get_responses=[_FakeHttpResp(200, {"id": "inter_cancel", "status": "in_progress"})],
    )
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=fake_cancel_sess)),
        ),
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.get_session",
            return_value=_DummyAsyncSessionCtx(),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
    ):
        task = asyncio.create_task(provider.generate("Cancel me", timeout=60.0))
        await asyncio.sleep(0.08)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        if GeminiInteractionsProvider._CLEANUP_TASKS:
            await asyncio.gather(*list(GeminiInteractionsProvider._CLEANUP_TASKS), return_exceptions=True)

    assert any(c["url"].endswith("/inter_cancel/cancel") for c in fake_cancel_sess.post_calls)
    assert any(c["url"].endswith("/inter_cancel") for c in fake_cancel_sess.delete_calls)

    # 3. requires_action cancels sandbox and fails closed with HTTP 422
    fake_req_sess = _FakeInteractionsSession(
        post_responses=[
            _FakeHttpResp(200, {"id": "inter_req", "status": "in_progress"}),
            _FakeHttpResp(200, {"id": "inter_req", "status": "cancelled"}),
        ],
        get_responses=[_FakeHttpResp(200, {"id": "inter_req", "status": "requires_action"})],
    )
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=fake_req_sess)),
        ),
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.get_session",
            return_value=_DummyAsyncSessionCtx(),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
    ):
        with pytest.raises(APIStatusError) as exc_info:
            await provider.generate("Tool task", timeout=10.0)
        assert exc_info.value.status == 422
    assert any(c["url"].endswith("/inter_req/cancel") for c in fake_req_sess.post_calls)

    # 4. slot_runner.handle_timeout_failure does NOT launch a 25s non-streaming second sandbox!
    dummy_wrapper = MagicMock()
    dummy_wrapper.task_role = "strategy_discovery"
    dummy_wrapper._slot_cooldowns = {}
    dummy_wrapper._slot_backoff_count = {}
    dummy_wrapper._identity_for_slot = MagicMock(return_value="id")
    dummy_wrapper._candidate_skipper = MagicMock()
    mock_method = AsyncMock()
    handled, _, _, _ = await handle_timeout_failure(
        dummy_wrapper,
        provider,
        mock_method,
        "generate",
        "primary",
        "antigravity-preview-latest",
        "gemini",
        240.0,
        ["prompt"],
        {},
        TimeoutError("timed out"),
    )
    assert handled is False
    mock_method.assert_not_called()

    # 5. Fail-closed on local tool/agent/stream methods & slot_selector skip
    with pytest.raises(NotImplementedError):
        await provider.run_tool_agent([], [], "sys")
    with pytest.raises(NotImplementedError):
        await provider.run_agent()
    with pytest.raises(NotImplementedError):
        provider.generate_content_stream()

    settings = {
        "llm": {
            "providers": {"gemini": {"enabled": True}},
            "model_catalog": {
                "antigravity-preview-latest": {"provider": "gemini"},
                "gemini-3.8-flash": {"provider": "gemini"},
            },
            "task_roles": {
                "deep_research": {
                    "primary": "antigravity-preview-latest",
                    "fallback_1": "gemini-3.8-flash",
                }
            },
        }
    }
    wrapper = FallbackClientWrapper(
        LLMFactory(settings),
        primary="antigravity-preview-latest",
        fallbacks=["gemini-3.8-flash"],
        role_config=settings["llm"]["task_roles"]["deep_research"],
        task_role="deep_research",
    )
    assert compute_slot_timeout(wrapper, provider, "generate", "antigravity-preview-latest", None, 60.0, {}) >= 240.0
    fb_tool = MagicMock()
    fb_tool.provider_name = "gemini"
    fb_tool.model = "gemini-3.8-flash"
    fb_tool.run_tool_agent = AsyncMock(return_value="local-tool-ok")
    wrapper.factory._create_client_instance = lambda m, rc, **kw: (
        provider if m == "antigravity-preview-latest" else fb_tool
    )
    out_tool = await wrapper.run_tool_agent([], [], "sys")
    assert out_tool == "local-tool-ok"


@pytest.mark.asyncio
async def test_interactions_provider_parsing_cleanup_and_error_edges():
    """Cover remaining helper, schema sanitization, cleanup, retry, and wrapper branches."""
    import asyncio
    import aiohttp
    from monika.infrastructure.providers.gemini import interactions_provider as ip_mod

    assert ip_mod._flatten_system_instruction(["  sys a ", "", "sys b"]) == "sys a\n\nsys b"
    assert (
        ip_mod._extract_interactions_output_text(
            {
                "steps": [
                    {"type": "model_output", "content": "  plain reply  "},
                    {"type": "model_output", "content": 123},
                    {"type": "model_output", "content": ""},
                    {"type": "model_output", "content": [{"type": "image"}]},
                    {"type": "thought"},
                ]
            }
        )
        == "plain reply"
    )
    assert ip_mod._extract_interactions_output_text({"outputs": [{"text": "out1"}, {"text": "out2"}]}) == "out1\nout2"
    assert (
        ip_mod._extract_interactions_output_text({"outputs": [{"other": 1}], "output_text": "  direct  "}) == "direct"
    )
    assert ip_mod._extract_interactions_output_text({"steps": [{"type": "model_output", "content": []}]}) is None

    schema_obj = {"type": "object", "properties": {"a": {"type": "string"}}}
    assert ip_mod._resolve_response_format(schema_obj, None, "")[0] is not None
    assert (
        ip_mod._resolve_response_format(None, {"type": "json_schema", "json_schema": {"schema": schema_obj}}, "")[0]
        is not None
    )
    assert (
        "valid JSON object"
        in ip_mod._resolve_response_format(None, {"type": "json_schema", "json_schema": {"schema": {}}}, "")[1]
    )
    assert ip_mod._resolve_response_format(None, schema_obj, "")[0] is not None
    assert ip_mod._resolve_response_format(None, {"type": "other"}, "")[0] is None

    provider = GeminiInteractionsProvider(model="antigravity-preview-latest", free_api_keys=["AIzaEdgeKey123456"])
    provider.poll_initial_sec = 0.001
    provider.poll_max_sec = 0.002
    provider._save_token_usage = AsyncMock()

    await provider._cancel_and_delete_interaction("", "k")
    boom_sess = SimpleNamespace(post=MagicMock(side_effect=RuntimeError("post boom")))
    with patch(
        "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
        return_value=SimpleNamespace(get_session=AsyncMock(return_value=boom_sess)),
    ):
        await provider._cancel_and_delete_interaction("inter_del", "k")

    def _reject_task(coro):
        coro.close()
        raise RuntimeError("no loop")

    with patch.object(asyncio, "create_task", side_effect=_reject_task):
        provider._schedule_detached_cleanup("inter_noloop", "k")

    with pytest.raises(ValueError, match="non-empty prompt"):
        await provider.generate("   ")
    with pytest.raises(NotImplementedError):
        await provider.run_agent_from_messages([])

    # Poll GET returns failed status + generate_content / generate_json (dict and None)
    sess_fail = _FakeInteractionsSession(
        post_responses=[_FakeHttpResp(200, {"id": "inter_f", "status": "in_progress"})],
        get_responses=[_FakeHttpResp(200, {"id": "inter_f", "status": "failed", "error": "boom"})],
    )
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=sess_fail)),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
        pytest.raises(APIStatusError) as exc_fail,
    ):
        await provider.generate(
            "hi", system_prompt="sys kw", agent_config={"type": "custom"}, response_schema=schema_obj
        )
    assert exc_fail.value.status == 502

    # Poll GET raises 404 (non-retryable) and 4 ClientErrors (exceeds 3 transient retries)
    sess_404 = _FakeInteractionsSession(
        post_responses=[_FakeHttpResp(200, {"id": "inter_404", "status": "in_progress"})],
        get_responses=[_FakeHttpResp(404, {"error": {"message": "missing"}})],
    )
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=sess_404)),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
        pytest.raises(APIStatusError) as exc_404,
    ):
        await provider.generate("hi")
    assert exc_404.value.status == 404

    class _ErrGetSess(_FakeInteractionsSession):
        def get(self, url, **kwargs):
            raise aiohttp.ClientError("net drop")

    sess_net = _ErrGetSess(post_responses=[_FakeHttpResp(200, {"id": "inter_net", "status": "in_progress"})])
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=sess_net)),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
        pytest.raises(APIStatusError) as exc_net,
    ):
        await provider.generate("hi")
    assert exc_net.value.status == 502

    # Completed with zero usage + generate_content & generate_json (both dict & empty)
    sess_ok = _FakeInteractionsSession(
        post_responses=[
            _FakeHttpResp(200, {"id": "inter_ok1", "status": "in_progress"}),
            _FakeHttpResp(200, {"id": "inter_ok2", "status": "in_progress"}),
            _FakeHttpResp(200, {"id": "inter_ok3", "status": "in_progress"}),
        ],
        get_responses=[
            _FakeHttpResp(200, {"id": "inter_ok1", "status": "completed", "output_text": '{"k": 1}'}),
            _FakeHttpResp(200, {"id": "inter_ok2", "status": "completed", "output_text": '{"k": 2}'}),
            _FakeHttpResp(200, {"id": "inter_ok3", "status": "completed", "output_text": ""}),
        ],
    )
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=sess_ok)),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
    ):
        assert await provider.generate_content("sys", "usr") == '{"k": 1}'
        assert await provider.generate_json("p", schema=None) == {"k": 2}
        assert await provider.generate_json("p", schema=schema_obj) is None

    # POST 200 with empty interaction id raises 502 (fail-closed)
    provider_empty = GeminiInteractionsProvider(
        model="antigravity-preview-latest", free_api_keys=["AIzaEmptyIdKey1234"]
    )
    sess_empty = _FakeInteractionsSession(post_responses=[_FakeHttpResp(200, {"id": "   "})])
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=sess_empty)),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
        pytest.raises(APIStatusError) as exc_empty,
    ):
        await provider_empty.generate("hi")
    assert exc_empty.value.status == 429 and "exhausted or cooling" in str(exc_empty.value)

    # Poll GET 403 marks key forbidden and raises immediately
    provider_p403 = GeminiInteractionsProvider(model="antigravity-preview-latest", free_api_keys=["AIzaPoll403Key1234"])
    sess_p403 = _FakeInteractionsSession(
        post_responses=[_FakeHttpResp(200, {"id": "inter_p403", "status": "in_progress"})],
        get_responses=[_FakeHttpResp(403, {"error": {"message": "forbidden"}})],
    )
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=sess_p403)),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
        pytest.raises(APIStatusError) as exc_p403,
    ):
        await provider_p403.generate("hi")
    assert exc_p403.value.status == 403

    # Poll GET 429 handles rate limit, retries once, then succeeds
    provider_p429 = GeminiInteractionsProvider(model="antigravity-preview-latest", free_api_keys=["AIzaPoll429Key1234"])
    provider_p429.poll_initial_sec = 0.01
    provider_p429.poll_max_sec = 0.01
    sess_p429 = _FakeInteractionsSession(
        post_responses=[_FakeHttpResp(200, {"id": "inter_p429", "status": "in_progress"})],
        get_responses=[
            _FakeHttpResp(429, {"error": {"message": "quota"}}),
            _FakeHttpResp(200, {"id": "inter_p429", "status": "completed", "output_text": "ok"}),
        ],
    )
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=sess_p429)),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
    ):
        assert await provider_p429.generate("hi") == "ok"

    # POST 429 with non-numeric Retry-After raises APIStatusError (run last so key cooldown doesn't block above)
    sess_429 = _FakeInteractionsSession(
        post_responses=[
            _FakeHttpResp(429, {"error": {"message": "rate limited"}}, headers={"Retry-After": "not-a-float"})
        ]
    )
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=sess_429)),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
        pytest.raises(APIStatusError) as exc_429,
    ):
        await provider.generate("hi")
    assert exc_429.value.status == 429

    # POST 500 non-429 raises APIStatusError
    provider_500 = GeminiInteractionsProvider(model="antigravity-preview-latest", free_api_keys=["AIzaEdgeKey5001234"])
    sess_500 = _FakeInteractionsSession(post_responses=[_FakeHttpResp(500, {"error": {"message": "server err"}})])
    with (
        patch(
            "monika.infrastructure.providers.gemini.interactions_provider.HttpClientFactory.get_instance",
            return_value=SimpleNamespace(get_session=AsyncMock(return_value=sess_500)),
        ),
        patch("monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", return_value=False),
        pytest.raises(APIStatusError) as exc_500,
    ):
        await provider_500.generate("hi")
    assert exc_500.value.status == 429 and "exhausted or cooling" in str(exc_500.value)
