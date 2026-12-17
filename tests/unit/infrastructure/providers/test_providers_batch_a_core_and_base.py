"""Comprehensive unit coverage for Wave 3E Batch A: base/, capability_resolution/, catalog, identity, and breaker."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest
import yaml

from monika.core.models.schema import ModelCatalogDocument, ModelSpec, CapabilitiesSpec, ProviderSpec
from monika.core.models.store import ModelCatalogLoadError, ModelCatalogStore
from monika.infrastructure.providers.backend_identity import (
    BackendIdentity,
    FailoverCandidateSkipper,
    FailureScope,
    is_free_candidate_model,
    sanitize_endpoint_url,
    scope_for_failover_reason,
)
from monika.infrastructure.providers.base.call_prep import extract_retry_after, prepare_provider_call
from monika.infrastructure.providers.base.client import BaseLLMClient
from monika.infrastructure.providers.base.mock_models import MockBlock, MockResponse
from monika.infrastructure.providers.base.telemetry import (
    build_session_affinity_headers,
    infer_subsystem,
    infer_task_role,
    log_tool_call_record,
    preserve_reasoning_signatures,
    save_token_usage_record,
)
from monika.infrastructure.providers.base.token_flush import TokenFlushWorkerRuntime
from monika.infrastructure.providers.capabilities import DEFAULT_CAPABILITIES
from monika.infrastructure.providers.capability_resolution.context_limits import (
    clamp_reasoning_effort,
    map_effort_for_model,
    resolve_effective_context_window,
    resolve_stale_timeout_floor,
)
from monika.infrastructure.providers.capability_resolution.headroom import (
    budget_to_thinking_level,
    effort_to_thinking_budget,
    headroom_already_resolved,
    is_max_tokens_headroom_resolved,
    resolve_effective_max_tokens,
    resolve_effective_role_params,
    validate_role_token_headroom,
)
from monika.infrastructure.providers.capability_resolution.lookup import (
    get_model_capabilities,
    normalize_decision_model_alias,
)
from monika.infrastructure.providers.circuit_breaker import EndpointBlackhole, ProviderCircuitBreaker


class _DummyClient(BaseLLMClient):
    """Minimal concrete BaseLLMClient for exercising shared base methods."""

    def __init__(self, model: str = "claude-sonnet-5", **kwargs: Any) -> None:
        super().__init__(model=model, **kwargs)
        self.generate_results: list[Optional[str]] = []
        self.json_results: list[Any] = []
        self.prompts_seen: list[str] = []

    async def generate(
        self,
        prompt: str,
        system: str = "",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        self.prompts_seen.append(prompt)
        return self.generate_results.pop(0) if self.generate_results else "ok"

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Any:
        self.prompts_seen.append(prompt)
        return self.json_results.pop(0) if self.json_results else {"ok": True}

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        return {"messages": messages, "tools": tools}


def test_mock_models_full_properties_and_response() -> None:
    empty_block = MockBlock(type="text")
    assert empty_block.type == "text"
    assert empty_block.text is None
    assert empty_block.name is None
    assert empty_block.input is None
    assert empty_block.id is None

    rich_block = MockBlock(
        type="tool_use",
        text="hello",
        name="scan",
        input={"x": 1},
        id="tu-1",
        thought=True,
        thought_signature="sig-1",
        thoughtSignature="sig-2",
        extra="kept",
        skipped=None,
    )
    assert rich_block.name == "scan"
    assert rich_block.input == {"x": 1}
    assert rich_block.id == "tu-1"
    assert rich_block["thought"] is True
    assert rich_block["thought_signature"] == "sig-1"
    assert rich_block["thoughtSignature"] == "sig-2"
    assert rich_block["extra"] == "kept"
    assert "skipped" not in rich_block

    resp = MockResponse(
        content=[rich_block],
        stop_reason="tool_use",
        input_tokens=11,
        output_tokens=22,
        thinking_tokens=33,
        cached_tokens=44,
        cache_creation_tokens=55,
        reasoning_items=[{"summary": "ok"}],
    )
    assert resp.usage.input_tokens == 11
    assert resp.usage.output_tokens == 22
    assert resp.usage.thinking_tokens == 33
    assert resp.usage.cache_read_input_tokens == 44
    assert resp.usage.cache_creation_input_tokens == 55
    assert resp.reasoning_items == [{"summary": "ok"}]
    assert MockResponse().content == []


def test_capabilities_catalog_properties_and_validation(tmp_path: Path) -> None:
    assert DEFAULT_CAPABILITIES.supports_tool_calling is True
    assert DEFAULT_CAPABILITIES.supports_structured_outputs is True

    bad_catalog = tmp_path / "models.yaml"
    bad_catalog.write_text("[]\n", encoding="utf-8")
    store = ModelCatalogStore(models_path=bad_catalog, seed_path=tmp_path / "no_seed.yaml")
    with pytest.raises((ModelCatalogLoadError, ValueError)):
        store.get_snapshot()


def test_lookup_aliases_and_family_heuristics() -> None:
    assert get_model_capabilities(None) is DEFAULT_CAPABILITIES
    assert normalize_decision_model_alias("openrouter/kev") == "jaredpalmer/kev-4b"
    assert normalize_decision_model_alias("typesafe/jev-latest", route_typesafe_to_openrouter=True) == (
        "typesafe/jev-1.14"
    )
    assert normalize_decision_model_alias("jev-router", route_typesafe_to_openrouter=True) == ("typesafe/jev-router")
    assert normalize_decision_model_alias("custom-unknown-model") == "custom-unknown-model"

    assert get_model_capabilities("9r/openrouter/free").max_output_tokens >= 4096
    assert get_model_capabilities("anthropic/opus-5.5").max_output_tokens == 32768
    assert get_model_capabilities("anthropic/opus-5.5-preview").max_output_tokens == 32768
    assert get_model_capabilities("my-custom-gpt-5.4-tag").max_output_tokens == 32768

    whisper_caps = get_model_capabilities("anthropic/9r/custom-whisper-x")
    assert whisper_caps.max_output_tokens == 448 and not whisper_caps.supports_streaming

    assert get_model_capabilities("custom-haiku-x").max_output_tokens == 8192
    assert get_model_capabilities("custom-sonnet-x").max_output_tokens == 64000
    assert get_model_capabilities("custom-gemini-transcribe").max_output_tokens == 4096
    assert get_model_capabilities("custom-gemini-live").max_output_tokens == 8192
    assert get_model_capabilities("custom-gemini-next").max_output_tokens == 65536
    assert get_model_capabilities("custom-gpt-5.6-test").max_output_tokens == 65536
    assert get_model_capabilities("custom-gpt-5-nano").max_output_tokens == 16384
    assert get_model_capabilities("custom-gpt-5-std").max_output_tokens == 32768
    assert get_model_capabilities("custom-x-r1").requires_reasoning_roundtrip is True
    assert get_model_capabilities("custom-deepseek-4").max_output_tokens == 32768
    assert get_model_capabilities("custom-deepseek-plain").max_output_tokens == 16384
    assert get_model_capabilities("custom-qwen3-next").max_output_tokens == 32768
    assert get_model_capabilities("custom-kimi-next").context_window == 128000
    assert get_model_capabilities("custom-reasoning-engine").supports_native_thinking is True
    assert get_model_capabilities("custom-liquid-next").context_window == 64000
    assert get_model_capabilities("custom-typesafe-x").context_window == 64000
    assert get_model_capabilities("custom-unknown:free").context_window >= 32768


def test_context_limits_and_effort_mapping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_effective_context_window("m", proxy_limit=8000) == 8000
    assert resolve_effective_context_window("m", settings={"context_window": 111}) == 111
    doc_override = ModelCatalogDocument(
        providers={
            "custom_p": ProviderSpec(
                id="custom_p", display_name="Custom P", kind="direct", default_context_window=98304
            )
        },
        models={
            "custom-ctx-model": ModelSpec(
                id="custom-ctx-model",
                provider="custom_p",
                wire_model="custom-ctx-model",
                capabilities=CapabilitiesSpec(context_window=65536),
            )
        },
    )
    m_yaml = tmp_path / "ctx_models.yaml"
    m_yaml.write_text(yaml.safe_dump(doc_override.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    scoped = ModelCatalogStore(models_path=m_yaml, seed_path=tmp_path / "seed.yaml")
    with monkeypatch.context() as mp:
        mp.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: scoped))
        assert resolve_effective_context_window("custom-ctx-model") == 65536
        assert resolve_effective_context_window("unknown-on-custom", provider_name="custom_p") == 98304
    assert resolve_effective_context_window("m", provider_name="openai") == 128000
    assert resolve_effective_context_window("m", settings={"llm": "bad"}, provider_name="groq") == 32768
    assert resolve_effective_context_window("claude-opus-5", provider_name="anthropic") == 500000
    assert resolve_effective_context_window(None, settings={"context_window": 99999}) == 99999
    assert resolve_effective_context_window(None, provider_name="gemini") == 1048576
    assert resolve_effective_context_window(None, provider_name="anthropic") == 200000
    assert resolve_effective_context_window(None, provider_name="deepseek") == 128000
    assert resolve_effective_context_window(None, provider_name="openai") == 128000
    assert resolve_effective_context_window(None, provider_name="groq") == 32768
    assert resolve_effective_context_window(None, provider_name="typesafe") == 64000
    assert resolve_effective_context_window(None, provider_name="ollama") == 32768
    assert resolve_effective_context_window(None, provider_name="9router") == 128000
    assert resolve_effective_context_window("mystery-model", provider_name="custom") == 32768

    assert resolve_stale_timeout_floor("plain", default_timeout=45.0, thinking_level="high") == 600.0
    assert resolve_stale_timeout_floor("plain", default_timeout=45.0, thinking_level="medium") == 360.0
    assert resolve_stale_timeout_floor("plain", default_timeout=45.0, thinking_budget=10000) == 600.0
    assert resolve_stale_timeout_floor("plain", default_timeout=45.0, thinking_budget=2048) == 360.0
    assert resolve_stale_timeout_floor("plain", default_timeout=45.0, supports_native_thinking=True) == 360.0
    assert resolve_stale_timeout_floor("my-reasoning-model", default_timeout=45.0) == 360.0
    assert resolve_stale_timeout_floor("plain-model", default_timeout=45.0) == 45.0
    assert resolve_stale_timeout_floor(None, default_timeout=45.0) == 45.0
    assert resolve_stale_timeout_floor("custom-r1", default_timeout=45.0) == 360.0

    assert clamp_reasoning_effort("o3-mini", "invalid") == "medium"
    assert clamp_reasoning_effort("o1-mini", "high") == "medium"
    assert clamp_reasoning_effort("gpt-4o", "low") == "low"

    assert map_effort_for_model("none", model_name="gpt-4o", provider_name="openai") is None
    assert map_effort_for_model("high", model_name="claude-sonnet-5", provider_name="anthropic") == "high"
    assert map_effort_for_model("max", model_name="claude-opus-4", provider_name="openrouter") == "max"
    assert map_effort_for_model("xhigh", model_name="llama-3.3-70b", provider_name="openrouter") == "high"
    assert map_effort_for_model("extended", model_name="gpt-5", provider_name="openai") == "xhigh"
    assert map_effort_for_model("max", model_name="gpt-4o", provider_name="openai") == "high"
    assert map_effort_for_model("max", model_name="gemini-4-hydrogen", provider_name="antigravity") == "xhigh"
    assert map_effort_for_model("max", model_name="gemini-4-argon", provider_name="antigravity") == "high"
    assert map_effort_for_model("high", model_name="generic", provider_name="other") == "high"


def test_headroom_resolution_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_max_tokens_headroom_resolved() is False
    with headroom_already_resolved(True):
        assert is_max_tokens_headroom_resolved() is True
    assert is_max_tokens_headroom_resolved() is False

    assert effort_to_thinking_budget("off") == 0
    assert effort_to_thinking_budget("high", quantized=False) == 8192
    assert effort_to_thinking_budget("high", quantized=True) >= 4096

    assert budget_to_thinking_level(512) == "minimal"
    assert budget_to_thinking_level(2000) == "low"
    assert budget_to_thinking_level(4096) == "medium"
    assert budget_to_thinking_level(8192) == "high"
    assert budget_to_thinking_level(20000) == "xhigh"
    assert budget_to_thinking_level(32000) == "max"

    assert (
        resolve_effective_max_tokens(
            "custom-m",
            provider_name="anthropic",
            settings={"llm": "not-dict"},
            thinking_level=None,
            max_tokens_includes_thinking=True,
            requested_max_tokens=2048,
        )
        == 2048
    )
    assert (
        resolve_effective_max_tokens(
            "custom-m",
            provider_name="anthropic",
            settings={"llm": {"models": {"custom-m": "bad"}, "providers": {"anthropic": "bad"}}},
            thinking_level="none",
        )
        == 4096
    )
    assert (
        resolve_effective_max_tokens(
            "claude-sonnet-5",
            provider_name="anthropic",
            settings={"llm": {"models": {"claude-sonnet-5": {"max_tokens": 12000}}, "providers": {}}},
            requested_max_tokens=16000,
        )
        == 16000
    )
    assert (
        resolve_effective_max_tokens(
            "custom-m",
            provider_name="anthropic",
            settings={"max_tokens": 3000},
            thinking_level="none",
        )
        == 3000
    )
    assert resolve_effective_max_tokens("gpt-oss-120b", provider_name="groq", requested_max_tokens=60000) <= 65536
    assert resolve_effective_max_tokens("qwen-70b", provider_name="groq", requested_max_tokens=30000) <= 32768
    assert resolve_effective_max_tokens("llama-8b", provider_name="groq", requested_max_tokens=20000) == 4096
    assert resolve_effective_max_tokens("deepseek-chat", provider_name="deepseek", requested_max_tokens=20000) == 8192
    assert (
        resolve_effective_max_tokens("deepseek/deepseek-v4", provider_name="openrouter", requested_max_tokens=30000)
        == 30000
    )
    assert resolve_effective_max_tokens("claude-3-7-sonnet", requested_max_tokens=60000) == 60000
    assert resolve_effective_max_tokens("gemini-2.5-flash", requested_max_tokens=60000) == 60000
    assert resolve_effective_max_tokens("o3", requested_max_tokens=60000) == 60000
    assert (
        resolve_effective_max_tokens(
            "custom-m",
            max_tokens_includes_thinking=True,
            requested_max_tokens=100,
            thinking_budget=4096,
        )
        == 4096
    )
    assert (
        resolve_effective_max_tokens(
            "custom-m",
            provider_name="anthropic",
            requested_max_tokens=None,
            thinking_budget=4096,
            min_answer_headroom=1024,
        )
        == 4096
    )
    assert (
        resolve_effective_max_tokens(
            "gemini-2.5-pro",
            provider_name="gemini",
            requested_max_tokens=None,
            thinking_budget=4096,
        )
        >= 20480
    )

    disabled_params = resolve_effective_role_params(
        task_role="coding_agent",
        model_name="claude-sonnet-5",
        provider_name="anthropic",
        role_config={"max_tokens": 4096},
        thinking_level="none",
    )
    assert disabled_params.thinking_budget == 0

    from monika.infrastructure.llm.adaptive_thinking import PerSymbolAdaptiveThinkingAllocator

    monkeypatch.setattr(PerSymbolAdaptiveThinkingAllocator, "get_thinking_budget_for_task", lambda *_a, **_kw: 0)
    zero_adaptive = resolve_effective_role_params(
        task_role="coding_agent",
        model_name="claude-sonnet-5",
        provider_name="anthropic",
        role_config={"max_tokens": 4096},
        thinking_level="high",
    )
    assert zero_adaptive.thinking_budget == 0

    monkeypatch.setattr(PerSymbolAdaptiveThinkingAllocator, "get_thinking_budget_for_task", lambda *_a, **_kw: 4096)
    small_reserve = resolve_effective_role_params(
        task_role="coding_agent",
        model_name="claude-sonnet-5",
        provider_name="anthropic",
        role_config={"max_tokens": 8192},
        thinking_level="medium",
        min_answer_tokens=1024,
    )
    assert small_reserve.thinking_budget > 0

    huge_reserve = resolve_effective_role_params(
        task_role="coding_agent",
        model_name="claude-haiku-5.5",
        provider_name="anthropic",
        role_config={"max_tokens": 4096},
        thinking_level="medium",
        min_answer_tokens=999999,
    )
    assert huge_reserve.thinking_budget > 0

    assert validate_role_token_headroom({"llm": {"task_roles": []}})["ok"] is True
    report = validate_role_token_headroom(
        {
            "llm": {
                "task_roles": {
                    "bad_type": "skip",
                    "bad_max": {"max_tokens": 0},
                    "no_max": {"max_tokens": None, "thinking": "low"},
                    "non_str_thinking": {"max_tokens": 4096, "thinking": 123},
                    "dict_non_str": {"max_tokens": 4096, "thinking": {"openai": 123}},
                    "zero_budget": {"max_tokens": 4096, "thinking": "none"},
                    "conflict_dict": {"max_tokens": 2048, "thinking": {"openai": "low"}},
                }
            }
        }
    )
    assert report["ok"] is False
    assert len(report["errors"]) == 1
    assert len(report["conflicts"]) == 1


def test_backend_identity_and_circuit_breaker(monkeypatch: pytest.MonkeyPatch) -> None:
    assert sanitize_endpoint_url("https://user:pass@api.example.com/v1/?q=1#frag") == "https://api.example.com/v1"
    assert sanitize_endpoint_url("invalid-no-scheme/v1?q=2#h") == "invalid-no-scheme/v1"

    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.providers.backend_identity.httpx.URL",
            lambda _u: (_ for _ in ()).throw(ValueError("bad url")),
        )
        assert sanitize_endpoint_url("https://Fallback.Host/V1?x=1#frag") == "https://fallback.host/v1"

    assert is_free_candidate_model("openrouter/free") is True
    assert is_free_candidate_model("model-free") is True
    assert scope_for_failover_reason("billing") == FailureScope.CREDENTIAL
    assert scope_for_failover_reason("model_not_found") == FailureScope.MODEL
    assert scope_for_failover_reason("network_connection") == FailureScope.ENDPOINT
    assert scope_for_failover_reason("transient_other") is None

    clock = {"now": 100.0}
    monkeypatch.setattr("monika.infrastructure.providers.backend_identity.time.monotonic", lambda: clock["now"])

    skipper = FailoverCandidateSkipper(ttl_seconds=10.0)
    paid_id = BackendIdentity.create("openrouter", "openai/gpt-5", api_key="sk-1", endpoint_url="https://or.ai/v1")
    free_id = BackendIdentity.create("openrouter", "vendor/m:free", api_key="sk-1", endpoint_url="https://or.ai/v1")
    nokey_id = BackendIdentity.create("openrouter", "m2")

    skipper.record_failure(nokey_id, FailureScope.CREDENTIAL)
    skipper.record_failure(nokey_id, FailureScope.ENDPOINT)
    skipper.record_failure(paid_id, FailureScope.CREDENTIAL, billing_only=True)
    assert skipper.should_skip(free_id) == (False, "")
    assert skipper.should_skip(paid_id)[0] is True

    skipper.record_failure(paid_id, FailureScope.CREDENTIAL, billing_only=False)
    assert skipper.should_skip(free_id)[0] is True

    skipper.record_failure(paid_id, FailureScope.ENDPOINT)
    assert skipper.should_skip(free_id)[0] is True

    skipper.record_success(paid_id)
    skipper.record_success(nokey_id)
    assert skipper.should_skip(paid_id) == (False, "")

    skipper.record_failure(paid_id, FailureScope.MODEL)
    assert skipper.should_skip(paid_id)[0] is True
    skipper.record_failure(paid_id, FailureScope.CREDENTIAL)
    assert skipper.should_skip(paid_id)[0] is True

    clock["now"] = 120.0
    assert skipper.should_skip(paid_id) == (False, "")
    skipper.record_failure(paid_id, FailureScope.MODEL)
    skipper.clear()
    assert skipper.should_skip(paid_id) == (False, "")

    ProviderCircuitBreaker.reset()
    EndpointBlackhole.reset()
    cb_clock = {"t": 1000.0}
    monkeypatch.setattr("monika.infrastructure.providers.circuit_breaker.time.time", lambda: cb_clock["t"])
    try:
        ProviderCircuitBreaker.record_provider_success("fresh")
        for _ in range(3):
            ProviderCircuitBreaker.record_provider_failure("p1", is_server_or_timeout=True, reason="500")
        assert ProviderCircuitBreaker.is_provider_available("p1") is False

        cb_clock["t"] = 1100.0
        assert ProviderCircuitBreaker.is_provider_available("p1") is True
        assert ProviderCircuitBreaker.is_provider_available("p1") is False

        ProviderCircuitBreaker.record_provider_failure("p1", is_server_or_timeout=False, reason="400")
        assert ProviderCircuitBreaker.is_provider_available("p1") is True

        ProviderCircuitBreaker.record_provider_success("p1")
        for _ in range(3):
            ProviderCircuitBreaker.record_provider_failure("p1", model="m1", is_server_or_timeout=True)
        assert ProviderCircuitBreaker.is_provider_available("p1", model="m1") is False
        assert ProviderCircuitBreaker.is_provider_available("p1", model="m2") is True
        ProviderCircuitBreaker.record_provider_success("p1", model="m1")
        ProviderCircuitBreaker.record_provider_success("p1", model="m1")
        assert ProviderCircuitBreaker.is_provider_available("p1", model="m1") is True

        assert ProviderCircuitBreaker.is_model_blacklisted("p1", "not-bl") is False
        ProviderCircuitBreaker.blacklist_model("p1", "m-exp", "gone", duration=5.0)
        assert ProviderCircuitBreaker.is_model_blacklisted("p1", "m-exp") is True
        cb_clock["t"] = 1200.0
        assert ProviderCircuitBreaker.is_model_blacklisted("p1", "m-exp") is False

        assert EndpointBlackhole.is_blackholed("ep1") is False
        EndpointBlackhole.blackhole_endpoint("ep1", ttl_seconds=5.0)
        assert EndpointBlackhole.is_blackholed("ep1") is True
        cb_clock["t"] = 1300.0
        assert EndpointBlackhole.is_blackholed("ep1") is False
    finally:
        ProviderCircuitBreaker.reset()
        EndpointBlackhole.reset()


def test_call_prep_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    prep = prepare_provider_call("anthropic", "claude-sonnet-5", task_role="summarizer", max_tokens=2048)
    assert prep.thinking_budget == 0
    assert prep.thinking_enabled is False

    prep_code = prepare_provider_call(
        "anthropic", "claude-haiku-5.5", task_role="coding_agent", requested_budget=16384, max_tokens=2048
    )
    assert 0 < prep_code.thinking_budget < 16384

    assert extract_retry_after(None) is None
    assert extract_retry_after({"headers": {"retry-after": "1.5"}}) == 1.5
    assert extract_retry_after({"retry-after": "bad", "retry-after-ms": "bad"}) is None

    class _RespHolder:
        response = SimpleNamespace(headers={"retry-after": "2.5"})

    assert extract_retry_after(_RespHolder()) == 2.5
    assert extract_retry_after(SimpleNamespace(headers={"retry-after-ms": "500"})) == 0.5
    assert extract_retry_after({"resets_in_seconds": 9.0}) == 9.0

    monkeypatch.setattr("monika.infrastructure.providers.base.call_prep.time.time", lambda: 100.0)
    assert extract_retry_after({"resets_at": 115.0}) == 15.0
    assert extract_retry_after("rate limit resets_in_seconds=4.5") == 4.5
    assert extract_retry_after("rate limit resets_at=108") == 8.0
    assert extract_retry_after("retry after 3s") == 3.0
    assert extract_retry_after("retry in 250ms") == 0.25
    assert extract_retry_after("no retry hints here") is None


@pytest.mark.asyncio
async def test_token_flush_runtime_and_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.infrastructure.providers.base.token_flush import _drain_queue_to_db, _flush_token_usage_worker

    TokenFlushWorkerRuntime.reset()
    try:
        saved_batches: list[list[Any]] = []
        flushed_event = asyncio.Event()

        class _FakeSession:
            def add_all(self, batch: list[Any]) -> None:
                saved_batches.append(list(batch))

            async def commit(self) -> None:
                flushed_event.set()

        @asynccontextmanager
        async def _ok_get_session():
            yield _FakeSession()

        monkeypatch.setattr("monika.infrastructure.database.db.get_session", _ok_get_session)

        class _RaceEmptyQueue(asyncio.Queue[Any]):
            def __init__(self, *, empty_before_raise: int = 1) -> None:
                super().__init__()
                self._left = empty_before_raise

            def empty(self) -> bool:
                if self._left > 0:
                    self._left -= 1
                    return False
                return True

            def get_nowait(self) -> Any:
                raise asyncio.QueueEmpty()

        assert await _drain_queue_to_db(asyncio.Queue()) == 0
        assert await _drain_queue_to_db(_RaceEmptyQueue()) == 0

        q_direct: asyncio.Queue[Any] = asyncio.Queue()
        q_direct.put_nowait(SimpleNamespace(id=99))
        assert await _drain_queue_to_db(q_direct) == 1
        assert len(saved_batches) == 1
        saved_batches.clear()
        flushed_event.clear()

        sleep_calls: list[float] = []
        sleep_event = asyncio.Event()

        async def _fast_sleep(delay: float) -> None:
            sleep_calls.append(delay)
            sleep_event.set()

        monkeypatch.setattr("monika.infrastructure.providers.base.token_flush.asyncio.sleep", _fast_sleep)

        q_worker: asyncio.Queue[Any] = asyncio.Queue()
        real_wait_for = asyncio.wait_for
        step = {"count": 0}

        async def _controlled_wait_for(aw: Any, timeout: float = 5.0) -> Any:
            step["count"] += 1
            if step["count"] == 1:
                aw.close()
                raise asyncio.TimeoutError()
            return await real_wait_for(aw, timeout=timeout)

        monkeypatch.setattr("monika.infrastructure.providers.base.token_flush.asyncio.wait_for", _controlled_wait_for)
        q_worker.put_nowait(SimpleNamespace(id=1))
        q_worker.put_nowait(SimpleNamespace(id=10))
        worker_task = asyncio.create_task(_flush_token_usage_worker(q_worker))
        await flushed_event.wait()
        worker_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker_task
        assert len(saved_batches) == 1 and len(saved_batches[0]) == 2

        class _PostTaskDoneRaceQueue(asyncio.Queue[Any]):
            def __init__(self) -> None:
                super().__init__()
                self._simulate_race = False

            def task_done(self) -> None:
                super().task_done()
                self._simulate_race = True

            def empty(self) -> bool:
                if self._simulate_race:
                    return False
                return super().empty()

            def get_nowait(self) -> Any:
                if self._simulate_race:
                    self._simulate_race = False
                    raise asyncio.QueueEmpty()
                return super().get_nowait()

        @asynccontextmanager
        async def _fail_get_session():
            raise RuntimeError("db down")
            yield _FakeSession()

        monkeypatch.setattr("monika.infrastructure.database.db.get_session", _fail_get_session)
        monkeypatch.setattr("monika.infrastructure.providers.base.token_flush.asyncio.wait_for", real_wait_for)
        q_fail: asyncio.Queue[Any] = asyncio.Queue()
        q_fail.put_nowait(SimpleNamespace(id=77))
        assert await _drain_queue_to_db(q_fail) == 1

        race_q = _PostTaskDoneRaceQueue()
        await race_q.put(SimpleNamespace(id=2))
        t2 = asyncio.create_task(_flush_token_usage_worker(race_q))
        await sleep_event.wait()
        await race_q.put(SimpleNamespace(id=3))
        t2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t2
        assert 1.0 in sleep_calls

        # Active queue -> get_queue again -> clean flush_and_stop hitting cls._queue = None & cls._flush_task = None
        q_active = TokenFlushWorkerRuntime.get_queue()
        assert q_active is TokenFlushWorkerRuntime.get_queue()
        await asyncio.sleep(0)
        assert await TokenFlushWorkerRuntime.flush_and_stop() == 0

        # Done task in _flush_tasks triggers `if not task.done()` False on reset()
        loop = asyncio.get_running_loop()
        done_task = loop.create_task(asyncio.sleep(0))
        await done_task
        TokenFlushWorkerRuntime._flush_tasks[loop] = done_task
        TokenFlushWorkerRuntime.reset()

        monkeypatch.setattr(asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(RuntimeError("no loop")))
        no_loop_q = TokenFlushWorkerRuntime.get_queue()
        assert TokenFlushWorkerRuntime.get_queue() is no_loop_q
        assert await TokenFlushWorkerRuntime.flush_and_stop() == 0
    finally:
        monkeypatch.undo()
        TokenFlushWorkerRuntime.reset()

    loop = asyncio.get_running_loop()
    done_task2 = loop.create_task(asyncio.sleep(0))
    await done_task2
    TokenFlushWorkerRuntime._flush_tasks[loop] = done_task2
    TokenFlushWorkerRuntime._queues[loop] = asyncio.Queue()
    TokenFlushWorkerRuntime._queue = asyncio.Queue()
    TokenFlushWorkerRuntime._flush_task = loop.create_task(asyncio.sleep(0))
    assert await TokenFlushWorkerRuntime.flush_and_stop() == 0
    await TokenFlushWorkerRuntime._flush_task
    assert await TokenFlushWorkerRuntime.flush_and_stop() == 0

    async def _uncancellable() -> None:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            await asyncio.sleep(5)

    stuck = loop.create_task(_uncancellable())
    await asyncio.sleep(0)
    TokenFlushWorkerRuntime._flush_tasks[loop] = stuck
    assert await TokenFlushWorkerRuntime.flush_and_stop(timeout=0.001) == 0
    TokenFlushWorkerRuntime.reset()

    # Outer task cancellation must propagate out of flush_and_stop
    entered_cancel_wait = asyncio.Event()

    async def _slow_cleanup() -> None:
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            entered_cancel_wait.set()
            await asyncio.sleep(0.2)
            raise

    slow_worker = loop.create_task(_slow_cleanup())
    await asyncio.sleep(0)
    TokenFlushWorkerRuntime._flush_tasks[loop] = slow_worker

    async def _caller() -> None:
        await TokenFlushWorkerRuntime.flush_and_stop(timeout=2.0)

    caller_task = loop.create_task(_caller())
    await asyncio.wait_for(entered_cancel_wait.wait(), timeout=1.0)
    caller_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller_task
    if not slow_worker.done():
        slow_worker.cancel()
        await asyncio.gather(slow_worker, return_exceptions=True)
    TokenFlushWorkerRuntime.reset()


@pytest.mark.asyncio
async def test_base_client_contract_and_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    prev_factory = BaseLLMClient._agent_harness_factory
    try:
        BaseLLMClient.register_agent_harness_factory(None)

        class _ReadOnlyKeySDK:
            def __init__(self) -> None:
                self.api_key = "old"

            @property
            def _api_key(self) -> str:
                return "locked"

        client = _DummyClient(base_max_tokens=1024, provider_name="openai")
        assert client.provider_name == "openai"
        client.provider_name = "anthropic"
        assert client.provider_name == "anthropic"
        client.set_thinking_budget(2048)
        assert client.thinking_budget == 2048

        client.client = _ReadOnlyKeySDK()
        client.set_active_watchdog("wd")
        client.set_api_key("new-key")
        assert client.client.api_key == "new-key"
        client.client = None
        client.set_api_key("none-sdk-key")
        client.client = SimpleNamespace(other=1)
        client.set_api_key("no-attr-key")

        assert isinstance(client._get_session_affinity_headers(), dict)
        assert BaseLLMClient._infer_task_role(None, "trade_reflection", None) == "trade_reflection"
        assert BaseLLMClient._infer_subsystem("debate", "x") == "debate"

        client.json_results = [{"yes": 1}, None]
        assert await client.generate_content(user_message="u", response_schema={"type": "object"}) == '{"yes": 1}'
        assert await client.generate_content(user_message="u", response_schema={"type": "object"}) is None

        client.generate_results = ["01234567890123456789tail", "plain", None]
        chunks = [
            c
            async for c in client.generate_content_stream(
                user_message="q",
                conversation_history=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": ""}],
            )
        ]
        assert chunks == ["01234567890123456789", "tail"]
        empty_hist_chunks = [
            c
            async for c in client.generate_content_stream(
                user_message="q", conversation_history=[{"role": "user", "content": ""}]
            )
        ]
        assert empty_hist_chunks == ["plain"]
        assert [c async for c in client.generate_content_stream(user_message="q")] == []

        assert await client.generate_json("p") == {"ok": True}

        client.json_results = [[1, 2]]
        assert await client.classify_json_with_diagnostic_retry("p", schema={"type": "array"}) == [1, 2]

        client.json_results = [{"items": [3, 4]}]
        assert await client.classify_json_with_diagnostic_retry("p", schema={"type": "array"}) == [3, 4]

        client.json_results = [{"bad": 1}, [5]]
        assert await client.classify_json_with_diagnostic_retry("p", schema={"type": "array"}, max_retries=1) == [5]

        client.json_results = [[1], {"req": "ok"}]
        assert await client.classify_json_with_diagnostic_retry(
            "p", schema={"type": "object", "required": ["req"]}, max_retries=1
        ) == {"req": "ok"}

        client.json_results = [None, {"ok": True}]
        assert await client.classify_json_with_diagnostic_retry("p", max_retries=1) == {"ok": True}

        client.json_results = [{"wrong": 1}, None, None]
        assert (
            await client.classify_json_with_diagnostic_retry(
                "p", schema={"type": "object", "required": ["req"]}, max_retries=1
            )
            is None
        )
        assert await client.classify_json_with_diagnostic_retry("p", max_retries=0) is None

        client.generate_results = ["", "hi-ask"]
        with pytest.raises(RuntimeError, match="returned empty/None"):
            await client.generate_text("p", task_role="default")
        assert await client.ask("p") == "hi-ask"

        with pytest.raises(RuntimeError, match="not registered"):
            await client.run_agent(None, "sys", "msg", [])
        with pytest.raises(RuntimeError, match="not registered"):
            await client.run_agent_from_messages(None, "sys", [], [])

        class _NoKwHarness:
            def __init__(self, llm_client: Any, settings: Any, max_tool_turns: int, tool_executor: Any) -> None:
                self.kwargs_seen = (llm_client, settings, max_tool_turns, tool_executor)

            async def run_agent(self, **_kw: Any) -> dict[str, Any]:
                return {"via": "run_agent"}

            async def run_agent_from_messages(self, **_kw: Any) -> dict[str, Any]:
                return {"via": "from_messages"}

        BaseLLMClient.register_agent_harness_factory(_NoKwHarness)
        assert await client.run_agent(None, "sys", "msg", []) == {"via": "run_agent"}
        assert await client.run_agent_from_messages(None, "sys", [], []) == {"via": "from_messages"}

        class _KwHarness(_NoKwHarness):
            def __init__(self, **kw: Any) -> None:
                super().__init__(kw["llm_client"], kw["settings"], kw["max_tool_turns"], kw["tool_executor"])

        BaseLLMClient.register_agent_harness_factory(_KwHarness)
        assert await client.run_agent(None, "sys", "msg", []) == {"via": "run_agent"}

        class _BadSigFactory:
            __signature__ = "not-a-signature"

            def __call__(self, **_kw: Any) -> _NoKwHarness:
                return _NoKwHarness(client, {}, 5, None)

        BaseLLMClient.register_agent_harness_factory(_BadSigFactory())
        assert await client.run_agent(None, "sys", "msg", []) == {"via": "run_agent"}
        assert client._preserve_reasoning_signatures([], "gemini") == []

        class _Sess:
            def __init__(self) -> None:
                self.added: list[Any] = []

            def add(self, obj: Any) -> None:
                self.added.append(obj)

        sess = _Sess()
        await client._log_tool_call(None, "s1", "t1", {}, {})
        await client._save_token_usage("gpt-4o", "gen", 10, 5, session=sess)
        assert len(sess.added) == 1
    finally:
        BaseLLMClient.register_agent_harness_factory(prev_factory)


@pytest.mark.asyncio
async def test_telemetry_helpers_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    for role, expected_sub in (
        ("stage1_role", "stage1"),
        ("news_cls", "news"),
        ("risk_check", "risk_gate"),
        ("specialist_tech", "specialist"),
        ("telegram_bot", "telegram"),
        ("memory_lesson", "memory"),
    ):
        assert infer_subsystem(role, "") == expected_sub

    assert infer_task_role("custom_role", "", "") == "custom_role"
    for task, expected_role in (
        ("stage1_fundamental", "stage1_fundamental"),
        ("stage2_run", "stage2_per_asset_primary"),
        ("session_trigger_check", "stage2_session_trigger"),
        ("debate_bear", "debate_bear"),
        ("debate_bull", "debate_bull"),
        ("panel_judge", "debate_judge"),
        ("news_class_job", "news_classification"),
        ("macro_overview_run", "news_digest_macro_overview"),
        ("digest_daily", "news_digest"),
        ("specialist_tech_1", "specialist_technical"),
        ("specialist_sent_1", "specialist_sentiment"),
        ("specialist_macro_1", "specialist_macro"),
        ("chat_cli", "chat_fast"),
        ("trade_reflection", "trade_reflection"),
        ("risk_eval", "portfolio_synthesis"),
        ("strategy_lab", "strategy_discovery"),
        ("misc", "default"),
    ):
        assert infer_task_role("", task, "") == expected_role

    or_headers = build_session_affinity_headers(SimpleNamespace(session_id="sid", provider_name="openrouter"))
    assert or_headers == {"X-Session-ID": "sid"}
    ds_headers = build_session_affinity_headers(SimpleNamespace(provider_name="deepseek", role="r1"))
    assert "x-session-id" in ds_headers
    oai_headers = build_session_affinity_headers(SimpleNamespace(provider_name="openai", role="r2"))
    assert "X-Client-Request-ID" in oai_headers
    assert build_session_affinity_headers(SimpleNamespace(session_id="sid", provider_name="other")) == {}

    msgs = [
        "raw-string",
        {"role": "assistant", "content": "plain-str"},
        {
            "role": "assistant",
            "content": [
                "text-block",
                {"type": "redacted_thinking", "data": "r"},
                {"type": "text", "text": "a", "thoughtSignature": "ts"},
                {"type": "reasoning", "text": "r"},
                {"type": "function", "encrypted_content": "enc"},
                {"type": "text", "text": "plain"},
            ],
        },
    ]
    non_vendor = preserve_reasoning_signatures(msgs, "groq")
    assert len(non_vendor[2]["content"]) == 4
    assert preserve_reasoning_signatures(msgs, "anthropic")[2]["content"][1]["type"] == "redacted_thinking"

    await save_token_usage_record(SimpleNamespace(provider_name="openai"), "gpt-4o", "t", 0, 0)

    committed: list[Any] = []

    class _GoodSession:
        def add(self, obj: Any) -> None:
            committed.append(obj)

        async def commit(self) -> None:
            pass

    @asynccontextmanager
    async def _good_session():
        yield _GoodSession()

    monkeypatch.setattr("monika.infrastructure.database.db.get_session", _good_session)
    await log_tool_call_record(SimpleNamespace(role="tester"), None, "s1", "t1", {}, {})
    assert len(committed) == 1

    span_ended = {"ended": False}

    class _FakeSpan:
        def end(self) -> None:
            span_ended["ended"] = True

    monkeypatch.setattr("monika.core.telemetry.tracing.context.get_current_trace_id", lambda: "trace-ok")
    monkeypatch.setattr("monika.core.telemetry.tracing.context.get_current_span_id", lambda: "span-parent")
    monkeypatch.setattr(
        "monika.core.telemetry.tracing.tracer.get_tracer",
        lambda: SimpleNamespace(start_span=lambda **_kw: _FakeSpan()),
    )

    class _UnnamedProvider:
        settings: dict[str, Any] = {}

    q = TokenFlushWorkerRuntime.get_queue()
    monkeypatch.setattr(q, "put_nowait", lambda *_a: (_ for _ in ()).throw(RuntimeError("q full")))
    try:
        await save_token_usage_record(
            _UnnamedProvider(),
            "gpt-4o",
            "t_happy",
            10,
            5,
            cycle_id="cyc-1",
            is_paid=None,
            is_direct_free_tier=None,
        )
        assert span_ended["ended"] is True

        monkeypatch.setattr("monika.core.telemetry.tracing.context.get_current_trace_id", lambda: None)
        await save_token_usage_record(
            SimpleNamespace(provider_name="openai", settings={}),
            "gpt-4o",
            "t_no_trace",
            10,
            5,
            is_paid=False,
            cost_source="custom_source",
        )
        await save_token_usage_record(
            SimpleNamespace(provider_name="openai", settings={}),
            "gpt-4o",
            "t_harness",
            10,
            5,
            is_paid=False,
            from_agent_harness=True,
        )

        @asynccontextmanager
        async def _bad_session():
            raise RuntimeError("db err")
            yield None

        monkeypatch.setattr("monika.infrastructure.database.db.get_session", _bad_session)
        await log_tool_call_record(SimpleNamespace(role="tester"), None, "s1", "t1", {}, {})

        monkeypatch.setattr(
            "monika.core.telemetry.tracing.context.get_current_cycle_id",
            lambda: (_ for _ in ()).throw(RuntimeError("no cycle")),
        )
        monkeypatch.setattr(
            "monika.core.analytics.pricing.cost_decimal_from_canonical",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("price err")),
        )
        monkeypatch.setattr(
            "monika.infrastructure.llm.cache_miss_detector.global_cache_miss_detector.check",
            lambda **_kw: (_ for _ in ()).throw(RuntimeError("cache err")),
        )
        monkeypatch.setattr(
            "monika.infrastructure.llm.cycle_budget_guard.get_cycle_budget_guard",
            lambda *_a: (_ for _ in ()).throw(RuntimeError("guard err")),
        )
        monkeypatch.setattr(
            "monika.infrastructure.llm.context_tracker.get_context_tracker",
            lambda: (_ for _ in ()).throw(RuntimeError("ctx err")),
        )
        monkeypatch.setattr(
            "monika.core.telemetry.token_budgeter.TokenBudgetManager.get_instance",
            lambda *_a: (_ for _ in ()).throw(RuntimeError("budget err")),
        )
        monkeypatch.setattr("monika.core.telemetry.tracing.context.get_current_trace_id", lambda: "trace-1")
        monkeypatch.setattr(
            "monika.core.telemetry.tracing.tracer.get_tracer",
            lambda: (_ for _ in ()).throw(RuntimeError("trace err")),
        )

        for kw in (
            {"model_name": "antigravity:x", "provider_name": "antigravity", "task_name": "per_asset_EURUSD"},
            {"model_name": "gemini-2.5-flash", "provider_name": "gemini", "is_direct_free_tier": True},
            {"model_name": "gpt-4o", "provider_name": "openai", "exact_cost": 0.01, "is_direct_free_tier": False},
            {"model_name": "gpt-4o", "provider_name": "openai", "is_direct_free_tier": False},
        ):
            client_obj = SimpleNamespace(provider_name=kw["provider_name"], settings={})
            await save_token_usage_record(
                client_obj,
                kw["model_name"],
                kw.get("task_name", "task"),
                10,
                5,
                exact_cost=kw.get("exact_cost"),
                is_direct_free_tier=kw.get("is_direct_free_tier"),
            )
    finally:
        monkeypatch.undo()
        TokenFlushWorkerRuntime.reset()
