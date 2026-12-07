"""Unit tests for OpenCode v2 Dual-Transport, Console/Go/Free routing, SystemOne, telemetry, and integrations."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import Any
import urllib.error
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.core.analytics.pricing import infer_provider_from_model, is_paid_model
from monika.core.config.profile_applicator import ProfileApplicator
from monika.domain.ports.diagnostics_runtime_port import AuthCliDiagnosticsSnapshot
from monika.infrastructure import auth as auth_pkg
from monika.infrastructure.adapters.diagnostics_runtime_adapter import InfrastructureDiagnosticsRuntimeAdapter
from monika.infrastructure.database.repositories.orchestrator_repository import SqlAlchemyOrchestratorRepository
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.streaming import StreamResult
from monika.infrastructure.providers.base_provider import MockBlock
from monika.infrastructure.providers.factory.factory import LLMFactory
from monika.infrastructure.providers.factory.provider_resolver import is_model_compatible_with_provider, is_model_paid
from monika.infrastructure.providers.opencode import acp_transport, alt_transports, models as oc_models
from monika.infrastructure.providers.opencode.acp_worker import ACPTurnOutput
from monika.infrastructure.providers.opencode.client import OpenCodeProvider, _parse_bool_flag
from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error
from monika.infrastructure.providers.provider_registry import ProviderRegistry


def test_models_v2_catalog_url_normalization_aliases_and_usage_metadata() -> None:
    assert oc_models.DEFAULT_OPENCODE_ZEN_ROOT == "https://opencode.ai/inference"
    assert oc_models.normalize_opencode_root("", "zen") == "https://opencode.ai/inference"
    assert oc_models.normalize_opencode_root("", "console") == "https://opencode.ai/inference"
    assert oc_models.normalize_opencode_root("", "free") == "https://opencode.ai/inference"
    assert oc_models.normalize_opencode_root("", "go") == "https://opencode.ai/inference/go"
    assert (
        oc_models.normalize_opencode_root("https://opencode.ai/inference/systemone/v1/systemone", "free")
        == "https://opencode.ai/inference"
    )

    # Plan-aware Muse Spark aliasing
    assert oc_models.resolve_opencode_model("opencode/muse-spark-1.3", plan="go")[0] == "muse-spark-1.3-contributor"
    assert oc_models.resolve_opencode_model("opencode/muse-spark-1.3", plan="zen")[0] == "muse-spark-1.3"
    assert oc_models.resolve_opencode_model("opencode/muse-spark-1.2", plan="console")[0] == "muse-spark-1.2"
    assert oc_models.resolve_opencode_model("opencode-go/deepseek-v4.1-flash")[0] == "deepseek-v4.1-flash"

    # Unknown fallback specs (systemone & -free)
    w_dec, sp_dec = oc_models.resolve_opencode_model("opencode/jev-2.0-free")
    assert w_dec == "jev-2.0-free" and sp_dec.dialect == "systemone" and sp_dec.is_free is True
    w_free, sp_free = oc_models.resolve_opencode_model("opencode/future-model-free")
    assert w_free == "future-model-free" and sp_free.is_free is True and sp_free.zdr is False

    # All 11 live free models + jev-1.13-free present
    free_ids = oc_models.get_opencode_free_model_ids()
    for fid in (
        "deepseek-v4.1-flash-free",
        "hy4-flash-free",
        "beam-free",
        "big-pickle",
        "flint-40b-free",
        "iceman-free",
        "mimo-v2.6-flash-free",
        "nemotron-3.5-lightning-free",
        "nemotron-3.5-super-vl-free",
        "seaglass-alpha-free",
        "tidepool-alpha-free",
        "jev-1.13-free",
    ):
        assert fid in free_ids

    # ZDR flags
    all_specs = oc_models.get_opencode_model_specs()
    assert all_specs["deepseek-v4.1-flash-free"].zdr is True
    assert all_specs["hy4-flash-free"].zdr is True
    assert all_specs["big-pickle"].zdr is False

    # Nested usage.opencode extraction (dict, object with model_extra, and chunk extra)
    nested_dict = {
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "cost": 0.0042,
        "opencode": {
            "billing_source": "balance",
            "allowance": 0.12,
            "tokens": {"reasoning": 25, "cache_read": 800, "cache_write_5m": 40, "cache_write_1h": 10},
        },
    }
    meta = oc_models.extract_opencode_usage_metadata(nested_dict)
    assert meta["billing_source"] == "balance"
    assert meta["raw_cost"] == 0.0042
    assert meta["allowance"] == 0.12
    assert meta["reasoning_tokens"] == 25
    assert meta["cache_read_tokens"] == 800
    assert meta["cache_creation_tokens"] == 50

    obj_usage = SimpleNamespace(
        model_extra={"cost": 0.0, "opencode": {"billing_source": "go-plus", "tokens": {"reasoning": 3}}},
    )
    meta_obj = oc_models.extract_opencode_usage_metadata(obj_usage)
    assert meta_obj["billing_source"] == "go-plus" and meta_obj["reasoning_tokens"] == 3
    meta_direct_oc = oc_models.extract_opencode_usage_metadata(SimpleNamespace(opencode={"billing_source": "free"}))
    assert meta_direct_oc["billing_source"] == "free"

    meta_extra = oc_models.extract_opencode_usage_metadata(
        None,
        {"cost": 0.01, "billing_source": "balance", "opencode": {"billing_source": "free"}},
    )
    assert meta_extra["billing_source"] == "free" and meta_extra["raw_cost"] == 0.01
    meta_keep = oc_models.extract_opencode_usage_metadata({"cost": 0.5}, {"cost": 0.9})
    assert meta_keep["raw_cost"] == 0.5

    # compute_cost_telemetry honors nested usage.opencode.billing_source
    assert oc_models.compute_cost_telemetry(
        "deepseek-v4.1-flash", "zen", False, {"opencode": {"billing_source": "free"}}
    ) == (
        False,
        0.0,
        "opencode_free",
    )
    assert oc_models.compute_cost_telemetry(
        "deepseek-v4.1-flash", "zen", False, {"opencode": {"billing_source": "go"}}
    ) == (
        False,
        0.0,
        "opencode_go_sub",
    )
    assert oc_models.compute_cost_telemetry("deepseek-v4.1-flash", "zen", False, nested_dict) == (
        True,
        0.0042,
        "opencode_zen_balance",
    )


def test_client_plan_precedence_zdr_and_transport_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_BASE_URL", raising=False)
    monkeypatch.delenv("OPENCODE_PLAN", raising=False)
    monkeypatch.delenv("OPENCODE_TRANSPORT", raising=False)
    monkeypatch.delenv("OPENCODE_ZDR_ONLY", raising=False)
    monkeypatch.setattr("monika.infrastructure.providers.opencode.client.vault.get_secret", lambda _k: None)
    monkeypatch.setattr(
        "monika.infrastructure.providers.opencode.client.find_opencode_binary", lambda _p=None: "/bin/oc"
    )

    assert _parse_bool_flag(True) is True
    assert _parse_bool_flag("yes") is True
    assert _parse_bool_flag("false") is False

    # 1. plan="zen" with default Go base_url in settings MUST resolve to Console root (no /go leak!)
    settings_go_default = {
        "llm": {
            "providers": {
                "opencode": {
                    "base_url": "https://opencode.ai/inference/go/openai/v1",
                }
            }
        }
    }
    p_zen = OpenCodeProvider(
        model="opencode/muse-spark-1.3",
        api_key="oc_sk_zen",
        plan="console",
        settings=settings_go_default,
    )
    assert p_zen.plan == "zen"
    assert p_zen.base_root == "https://opencode.ai/inference"
    assert p_zen.model == "muse-spark-1.3"
    assert p_zen._resolve_effective_transport() == "http"

    # 2. Free model without API key routes to ACP & plan="free" (even when settings.yaml sets plan="go")
    settings_yaml_go = {
        "llm": {
            "providers": {
                "opencode": {
                    "plan": "go",
                    "transport": "auto",
                    "base_url": "https://opencode.ai/inference/go/openai/v1",
                }
            }
        }
    }
    p_free = OpenCodeProvider(model="opencode/deepseek-v4.1-flash-free", settings=settings_yaml_go)
    assert p_free.plan == "free"
    assert p_free.base_root == "https://opencode.ai/inference"
    assert p_free._resolve_effective_transport() == "acp"

    # 2b. Free System One (jev-1.13-free) strips /go under config plan="go" (both direct & via LLMFactory/ProviderRegistry)
    p_jev_go_cfg = OpenCodeProvider(model="opencode/jev-1.13-free", settings=settings_yaml_go)
    assert p_jev_go_cfg.plan == "free"
    assert p_jev_go_cfg.base_root == "https://opencode.ai/inference"
    assert p_jev_go_cfg._resolve_effective_transport() == "systemone"

    factory_go_cfg = LLMFactory(
        {
            "llm": {
                "providers": settings_yaml_go["llm"]["providers"],
                "model_catalog": {
                    "opencode/jev-1.13-free": {"provider": "opencode"},
                    "opencode/deepseek-v4.1-flash-free": {"provider": "opencode"},
                },
                "task_roles": {},
            }
        }
    )
    c_jev_factory = factory_go_cfg._create_client_instance("opencode/jev-1.13-free", {"max_tokens": 512})
    assert isinstance(c_jev_factory, OpenCodeProvider)
    assert c_jev_factory.plan == "free"
    assert c_jev_factory.base_root == "https://opencode.ai/inference"
    assert c_jev_factory._resolve_effective_transport() == "systemone"

    c_ds_factory = factory_go_cfg._create_client_instance("opencode/deepseek-v4.1-flash-free", {"max_tokens": 512})
    assert isinstance(c_ds_factory, OpenCodeProvider)
    assert c_ds_factory.plan == "free"
    assert c_ds_factory.base_root == "https://opencode.ai/inference"
    assert c_ds_factory._resolve_effective_transport() == "acp"

    p_jev_explicit_go_nokey = OpenCodeProvider(model="opencode/jev-1.13-free", plan="go", settings=settings_yaml_go)
    assert p_jev_explicit_go_nokey.plan == "free"
    assert p_jev_explicit_go_nokey.base_root == "https://opencode.ai/inference"

    # 2c. Non-free models without API key MUST NOT route to ACP in auto mode (fail closed 401 via HTTP)
    for paid_oc_model in ("gemini-4-argon-contributor", "muse-spark-1.3-contributor", "opencode/glm-5.3"):
        p_paid_nokey = OpenCodeProvider(model=paid_oc_model, settings=settings_yaml_go)
        assert p_paid_nokey._resolve_effective_transport() == "http"

    # Non-free model without plan/base_url/key still defaults plan="free" but routes HTTP (fails closed 401)
    p_nonfree_bare = OpenCodeProvider(model="opencode/glm-5.3", settings={})
    assert p_nonfree_bare.plan == "free" and p_nonfree_bare._resolve_effective_transport() == "http"

    # 3. Free model WITH API key on official opencode.ai STILL routes to ACP in auto mode!
    p_free_with_key = OpenCodeProvider(model="opencode/deepseek-v4.1-flash-free", api_key="oc_sk_1", settings={})
    assert p_free_with_key._resolve_effective_transport() == "acp"

    # 4. Explicit base_url without /go infers zen; with loopback forces http in auto mode
    p_loopback = OpenCodeProvider(
        model="opencode/deepseek-v4.1-flash-free",
        api_key="oc_sk_1",
        base_url="http://127.0.0.1:9999/openai/v1",
    )
    assert p_loopback.plan == "zen"
    assert p_loopback._resolve_effective_transport() == "http"

    # 5. cfg_base without explicit plan infers go
    p_cfg_go = OpenCodeProvider(model="opencode/glm-5.3", api_key="oc_sk_go", settings=settings_go_default)
    assert p_cfg_go.plan == "go" and p_cfg_go.base_root == "https://opencode.ai/inference/go"

    # 6. Explicit transport="acp" and transport="http"
    assert OpenCodeProvider("opencode/glm-5.3", api_key="k", transport="acp")._resolve_effective_transport() == "acp"
    assert (
        OpenCodeProvider("opencode/deepseek-v4.1-flash-free", transport="http")._resolve_effective_transport() == "http"
    )

    # 7. zdr_only enforcement (fail-closed 403 for non-ZDR; env override)
    monkeypatch.setenv("OPENCODE_ZDR_ONLY", "true")
    p_non_zdr = OpenCodeProvider("opencode/big-pickle")
    assert p_non_zdr.zdr_only is True
    with pytest.raises(APIStatusError) as ei403:
        p_non_zdr._resolve_effective_transport()
    assert ei403.value.status == 403 and "zdr_only" in str(ei403.value)

    p_zdr_ok = OpenCodeProvider("opencode/deepseek-v4.1-flash-free", zdr_only=True)
    assert p_zdr_ok._resolve_effective_transport() == "acp"

    # 8. Keyless System One free model logs info (no warning)
    p_sys1 = OpenCodeProvider("opencode/jev-1.13-free", zdr_only=True)
    assert p_sys1._resolve_effective_transport() == "systemone"

    # 9. _get_acp_worker delegates to shared worker singleton when not injected
    fake_shared = SimpleNamespace(tag="shared")
    monkeypatch.setattr(
        "monika.infrastructure.providers.opencode.client.get_shared_opencode_acp_worker",
        lambda cli_path, api_key=None: fake_shared,
    )
    assert p_zdr_ok._get_acp_worker() is fake_shared


@pytest.mark.asyncio
async def test_acp_transport_and_systemone_and_gemini_thinking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.setattr("monika.infrastructure.providers.opencode.client.vault.get_secret", lambda _k: None)

    # 1. dispatch_acp helper & full invocation branches
    assert acp_transport._augment_system_for_response_format("sys", None) == "sys"
    assert "schema 'out'" in acp_transport._augment_system_for_response_format(
        "sys", {"type": "json_schema", "json_schema": {"name": "out", "schema": {"type": "object"}}}
    )
    assert "valid JSON object" in acp_transport._augment_system_for_response_format(None, {"type": "json_object"})
    assert acp_transport._augment_system_for_response_format("sys", {"type": "other"}) == "sys"
    assert acp_transport._is_tool_choice_none("none") is True
    assert acp_transport._is_tool_choice_none({"type": "none"}) is True
    assert acp_transport._is_tool_choice_none(None) is False

    fake_worker = SimpleNamespace(
        execute_turn=AsyncMock(
            side_effect=[
                ACPTurnOutput(
                    text='{"action": "BUY"}',
                    thinking="checking structure",
                    tool_calls=[MockBlock(type="tool_use", id="c1", name="get_quote", input={"symbol": "XAUUSD"})],
                    stop_reason="end_turn",
                    input_tokens=15,
                    output_tokens=8,
                    cached_tokens=200,
                    thinking_tokens=4,
                    cost_usd=0.0,
                ),
                ACPTurnOutput(
                    text="",
                    stop_reason="max_tokens",
                    input_tokens=10,
                    output_tokens=20,
                    cost_usd=0.02,
                ),
                ACPTurnOutput(
                    text='{"ok": true}',
                    stop_reason="end_turn",
                    input_tokens=5,
                    output_tokens=3,
                    cost_usd=0.0,
                ),
            ]
        )
    )
    p_acp = OpenCodeProvider(
        model="opencode/deepseek-v4.1-flash-free",
        acp_worker=fake_worker,
        role="debate",
        thinking_level="high",
    )
    save_mock = AsyncMock()
    monkeypatch.setattr(p_acp, "_save_token_usage", save_mock)

    # Force hot-path latency warning branch ONLY on first call, then return normal monotonic values
    orig_monotonic = acp_transport.time.monotonic
    mono_calls = {"n": 0}

    def _fake_monotonic() -> float:
        mono_calls["n"] += 1
        if mono_calls["n"] == 1:
            return 100.0
        if mono_calls["n"] == 2:
            return 115.0
        return orig_monotonic()

    monkeypatch.setattr(acp_transport.time, "monotonic", _fake_monotonic)

    resp1 = await p_acp.run_tool_agent(
        messages=[{"role": "user", "content": "quote gold"}],
        tools=[{"name": "get_quote", "description": "q", "input_schema": {"type": "object"}}],
        system_prompt="sys",
    )
    assert resp1.stop_reason == "tool_use"
    assert resp1.is_paid is False
    assert resp1.thinking_tokens == 4
    assert any(b.type == "thinking" for b in resp1.content)
    assert any(b.type == "tool_use" and b.name == "get_quote" for b in resp1.content)
    assert save_mock.call_args.kwargs["cost_source"] == "opencode_acp_free"
    assert save_mock.call_args.kwargs["input_is_uncached"] is True

    # Paid ACP turn with max_tokens stop_reason & tool_choice="none"
    p_acp_paid = OpenCodeProvider(model="opencode/glm-5.3", plan="zen", transport="acp", acp_worker=fake_worker)
    monkeypatch.setattr(p_acp_paid, "_save_token_usage", AsyncMock())
    resp2 = await p_acp_paid._generate_raw(
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"name": "t1", "input_schema": {}}],
        tool_choice="none",
    )
    assert resp2.stop_reason == "max_tokens"
    assert fake_worker.execute_turn.call_args.kwargs["tools"] is None

    # End-turn plain ACP classify_json
    parsed_acp = await p_acp.classify_json("return json")
    assert parsed_acp == {"ok": True}

    # Non-free OpenCode model in auto mode without API key fails closed with 401 (never spawns ACP)
    acp_sentinel = SimpleNamespace(execute_turn=AsyncMock(side_effect=AssertionError("ACP must not be called")))
    p_argon_nokey = OpenCodeProvider(
        model="gemini-4-argon-contributor",
        acp_worker=acp_sentinel,
        settings={"llm": {"providers": {"opencode": {"plan": "go", "transport": "auto"}}}},
    )
    with pytest.raises(APIStatusError) as ei_argon_401:
        await p_argon_nokey.generate("ping")
    assert ei_argon_401.value.status == 401
    assert acp_sentinel.execute_turn.await_count == 0

    # 2. System One (jev-1.13-free keyless + paid fail-closed + error + _generate_raw rejection)
    p_jev = OpenCodeProvider(model="opencode/jev-1.13-free")
    with pytest.raises(APIStatusError) as ei_gen:
        await p_jev.generate("not allowed")
    assert ei_gen.value.status == 400

    assert await p_jev.classify_json("p", schema=None) is None
    assert await p_jev.classify_json("p", schema={"type": "array"}) is None
    assert await p_jev.classify_json("p", decision_questions=[]) is None
    assert await p_jev.classify_json("p", decision_questions={}) is None

    class _FakeRespCtx:
        def __init__(self, status: int, payload: Any, text: str = "") -> None:
            self.status = status
            self._payload = payload
            self._text = text

        async def __aenter__(self) -> _FakeRespCtx:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

        async def json(self) -> Any:
            return self._payload

        async def text(self) -> str:
            return self._text

    captured_sys1_headers: list[dict[str, str]] = []

    class _FakeHttpSession:
        def __init__(self, responses: list[_FakeRespCtx]) -> None:
            self._responses = list(responses)

        def post(self, _url: str, *, headers: dict[str, str], json: dict[str, Any]) -> _FakeRespCtx:
            del json
            captured_sys1_headers.append(dict(headers))
            return self._responses.pop(0)

    sys1_ok_payload = {
        "model": "jev-1.13-free",
        "answers": {"urgent": {"type": "noul", "noul": 0.92}},
        "usage": {
            "input_tokens": 18,
            "output_tokens": 1,
            "cost": 0,
            "opencode": {"billing_source": "free", "tokens": {"cache_read": 5}},
        },
    }
    sys1_ok_payload_nocache = {
        "model": "jev-1.13-free",
        "answers": {"urgent": {"type": "noul", "noul": 0.92}},
        "usage": {"input_tokens": 18, "output_tokens": 1, "cost": 0, "opencode": {"billing_source": "free"}},
    }
    fake_http = _FakeHttpSession(
        [
            _FakeRespCtx(200, sys1_ok_payload),
            _FakeRespCtx(200, sys1_ok_payload_nocache),
            _FakeRespCtx(200, sys1_ok_payload_nocache),
            _FakeRespCtx(500, {}, text="upstream failure"),
        ]
    )
    fake_factory = SimpleNamespace(get_session=AsyncMock(return_value=fake_http))
    monkeypatch.setattr(alt_transports.HttpClientFactory, "get_instance", classmethod(lambda cls: fake_factory))
    monkeypatch.setattr(p_jev, "_save_token_usage", AsyncMock(side_effect=[None, RuntimeError("db err"), None]))

    res_jev = await p_jev.classify_json(
        "Card charged twice",
        system_prompt="triage",
        schema={"type": "object", "properties": {"urgent": {"type": "boolean", "description": "Is urgent?"}}},
    )
    assert res_jev is not None and res_jev["urgent"] is True
    assert "Authorization" not in captured_sys1_headers[0]

    # List decision_questions + non-fatal telemetry save failure + dict decision_questions
    res_jev2 = await p_jev.classify_json(
        "Check",
        decision_questions=[{"name": "urgent", "type": "boolean", "instructions": "urgent?"}],
        state=12345,
    )
    assert res_jev2 is not None and res_jev2["urgent"] == "YES"

    from monika.core.primitives.decision_primitives import Noul

    res_jev3 = await p_jev.classify_json("Check", decision_questions={"urgent": Noul(instructions="urgent?")})
    assert res_jev3 is not None and res_jev3["urgent"] == "YES"

    with pytest.raises(APIStatusError) as ei500:
        await p_jev.classify_json("Check", decision_questions=[{"name": "urgent", "type": "boolean"}])
    assert ei500.value.status == 500

    p_jev_paid = OpenCodeProvider(model="opencode/jev-1.14")
    with pytest.raises(APIStatusError) as ei401:
        await p_jev_paid._dispatch_systemone(state="s", questions={"u": {"type": "noul", "instructions": "q"}})
    assert ei401.value.status == 401

    p_jev_paid_key = OpenCodeProvider(model="opencode/jev-1.14", api_key="oc_sk_paid")
    monkeypatch.setattr(p_jev_paid_key, "_save_token_usage", AsyncMock())
    fake_http_paid = _FakeHttpSession([_FakeRespCtx(200, sys1_ok_payload)])
    monkeypatch.setattr(
        alt_transports.HttpClientFactory,
        "get_instance",
        classmethod(lambda cls: SimpleNamespace(get_session=AsyncMock(return_value=fake_http_paid))),
    )
    await p_jev_paid_key._dispatch_systemone(state="s", questions={"u": {"type": "noul", "instructions": "q"}})
    assert captured_sys1_headers[-1]["Authorization"] == "Bearer oc_sk_paid"

    # 3. Gemini dispatch preserves thinking_text, thoughtsTokenCount, thoughtSignature, and nested opencode meta
    p_gem = OpenCodeProvider(model="opencode/gemini-4-argon", api_key="oc_sk_g", plan="go")
    gem_save = AsyncMock()
    monkeypatch.setattr(p_gem, "_save_token_usage", gem_save)
    sr = StreamResult(
        text="answer",
        thinking_text="deep thoughts",
        tool_calls=[{"name": "get_quote", "args": {"s": "EURUSD"}, "thoughtSignature": "sig_tc"}],
        usage={
            "promptTokenCount": 30,
            "candidatesTokenCount": 12,
            "thoughtsTokenCount": 9,
            "opencode": {"billing_source": "go", "allowance": 0.05, "tokens": {"reasoning": 11, "cache_write_5m": 4}},
        },
    )
    setattr(sr, "thought_signature", "sig_thk")
    monkeypatch.setattr(alt_transports, "streaming_request", AsyncMock(return_value=sr))
    gem_resp = await p_gem._dispatch_generate_content(messages=[{"role": "user", "content": "hi"}])
    assert gem_resp.content[0].type == "thinking" and gem_resp.content[0]["thought_signature"] == "sig_thk"
    assert gem_resp.content[2].type == "tool_use" and gem_resp.content[2]["thought_signature"] == "sig_tc"
    assert gem_resp.thinking_tokens == 11
    assert gem_resp.cache_creation_tokens == 4
    assert gem_save.call_args.kwargs["thinking_tokens"] == 11
    assert gem_save.call_args.kwargs["cache_creation_tokens"] == 4

    # 4. OpenAI chat-completions, responses, and Anthropic messages nested usage.opencode telemetry
    from contextlib import asynccontextmanager
    from monika.infrastructure.providers.opencode import openai_transports as oai_tr

    class _SimpleStream:
        def __init__(self, items: list[Any]) -> None:
            self._items = list(items)

        def __aiter__(self) -> _SimpleStream:
            return self

        async def __anext__(self) -> Any:
            if not self._items:
                raise StopAsyncIteration
            return self._items.pop(0)

    p_chat = OpenCodeProvider(model="opencode/deepseek-v4.1-flash", api_key="oc_sk_chat", plan="go")
    chat_save = AsyncMock()
    monkeypatch.setattr(p_chat, "_save_token_usage", chat_save)
    chat_chunk = SimpleNamespace(
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=40,
            prompt_tokens_details=SimpleNamespace(cached_tokens=10),
            completion_tokens_details=SimpleNamespace(reasoning_tokens=5),
            model_extra={
                "cost": 0.0,
                "opencode": {
                    "billing_source": "go",
                    "allowance": 0.03,
                    "tokens": {"reasoning": 15, "cache_read": 50, "cache_write_5m": 8, "cache_write_1h": 2},
                },
            },
        ),
        choices=[SimpleNamespace(finish_reason="stop", delta=SimpleNamespace(content="ok"))],
    )
    p_chat.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=_SimpleStream([chat_chunk]))))
    )
    chat_resp = await p_chat._dispatch_chat_completions(messages=[{"role": "user", "content": "hi"}])
    assert chat_resp.thinking_tokens == 15 and chat_resp.cached_tokens == 50 and chat_resp.cache_creation_tokens == 10
    assert chat_save.call_args.kwargs["cache_creation_tokens"] == 10

    p_resp = OpenCodeProvider(model="opencode/gpt-6-luna", api_key="oc_sk_r", plan="go")
    monkeypatch.setattr(p_resp, "_save_token_usage", AsyncMock())
    monkeypatch.setattr(
        oai_tr,
        "execute_responses_request",
        AsyncMock(
            return_value=(
                StreamResult(
                    text="done",
                    usage={
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "opencode": {"billing_source": "go", "allowance": 0.02},
                    },
                ),
                {},
            )
        ),
    )
    await p_resp._dispatch_responses(messages=[{"role": "user", "content": "hi"}])

    p_msg = OpenCodeProvider(model="opencode/claude-haiku-5-5", api_key="oc_sk_m", plan="go")
    msg_save = AsyncMock()
    monkeypatch.setattr(p_msg, "_save_token_usage", msg_save)

    class _FakeAnthStream:
        def __aiter__(self) -> _FakeAnthStream:
            return self

        async def __anext__(self) -> Any:
            raise StopAsyncIteration

        async def get_final_message(self) -> Any:
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text="ok")],
                usage=SimpleNamespace(
                    input_tokens=20,
                    output_tokens=10,
                    cache_read_input_tokens=5,
                    cache_creation_input_tokens=1,
                    model_extra={"opencode": {"billing_source": "go", "tokens": {"cache_write_5m": 12}}},
                ),
            )

    @asynccontextmanager
    async def _anth_stream(**_kw: Any):
        yield _FakeAnthStream()

    p_msg._anthropic_client = SimpleNamespace(messages=SimpleNamespace(stream=_anth_stream))
    msg_resp = await p_msg._dispatch_messages(messages=[{"role": "user", "content": "hi"}])
    assert msg_resp.cache_creation_tokens == 12
    assert msg_save.call_args.kwargs["cache_creation_tokens"] == 12


def test_pricing_resolver_factory_registry_and_failover_v2(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. pricing.py
    assert infer_provider_from_model("opencode_go/deepseek-v4.1-flash") == "opencode"
    assert infer_provider_from_model("opencode-go/glm-5.3") == "opencode"
    assert infer_provider_from_model("opencode/jev-1.13-free") == "opencode"
    for fid in (
        "opencode/deepseek-v4.1-flash-free",
        "opencode/hy4-flash-free",
        "opencode/big-pickle",
        "opencode/nemotron-3.5-super-vl-free",
        "opencode/seaglass-alpha-free",
        "opencode/jev-1.13-free",
        "opencode/brand-new-free",
    ):
        assert is_paid_model(fid, provider="opencode") is False

    # 2. provider_resolver.py: all 11 free models compatible + is_model_paid respects plan
    for bare in (
        "big-pickle",
        "flint-40b-free",
        "nemotron-3.5-lightning-free",
        "nemotron-3.5-super-vl-free",
        "seaglass-alpha-free",
        "tidepool-alpha-free",
        "opencode/anything-custom",
    ):
        assert is_model_compatible_with_provider(bare, "opencode", {}) is True
    assert is_model_compatible_with_provider("opencode/deepseek-v4.1-flash-free", "openai", {}) is False
    assert is_model_compatible_with_provider("oc:custom-free", "opencode", {}) is True

    monkeypatch.delenv("OPENCODE_PLAN", raising=False)
    assert is_model_paid("opencode_go/deepseek-v4.1-flash", {}, {"opencode": {"plan": "zen"}}) is False
    assert is_model_paid("opencode/deepseek-v4.1-flash", {}, {"opencode": {"plan": "go"}}) is False
    assert is_model_paid("opencode/deepseek-v4.1-flash", {}, {"opencode": {"plan": "zen"}}) is True
    assert is_model_paid("opencode/deepseek-v4.1-flash", {}, {}) is True
    assert is_model_paid("opencode/deepseek-v4.1-flash-free", {}, {"opencode": {"plan": "zen"}}) is False
    assert is_paid_model("muse-spark-1.3-opencode", provider="opencode", plan="zen") is True
    assert is_paid_model("muse-spark-1.3-opencode", provider="opencode", plan="go") is False
    assert is_paid_model("muse-spark-1.2-opencode", provider="opencode", plan="zen") is True
    assert is_paid_model("muse-spark-1.2-opencode", provider="opencode", plan="go") is False

    # 3. factory.py & provider_registry.py: opencode_go inherits opencode config & forwards transport/zdr_only
    settings = {
        "llm": {
            "providers": {
                "opencode": {"enabled": True, "transport": "acp", "zdr_only": True, "cli_path": "/bin/oc"},
            },
            "model_catalog": {
                "oc-alias": {"provider": "opencode", "model_name": "opencode/deepseek-v4.1-flash-free"},
            },
            "task_roles": {},
        }
    }
    factory = LLMFactory(settings)
    c_go = factory._create_client_instance("opencode-go/deepseek-v4.1-flash", {"max_tokens": 2048})
    assert isinstance(c_go, OpenCodeProvider)
    assert c_go.plan == "go"
    assert c_go.transport_mode == "acp"
    assert c_go.zdr_only is True
    assert c_go.cli_path == "/bin/oc"

    c_alias = factory._create_client_instance("oc-alias", {"max_tokens": 2048})
    assert isinstance(c_alias, OpenCodeProvider) and c_alias.model == "deepseek-v4.1-flash-free"

    c_reg = ProviderRegistry.create_client("opencode_go", "glm-5.3", settings=settings, role_config={})
    assert isinstance(c_reg, OpenCodeProvider) and c_reg.plan == "go"
    c_reg_override = ProviderRegistry.create_client(
        "opencode_go", "glm-5.3", settings=settings, role_config={}, plan="zen"
    )
    assert isinstance(c_reg_override, OpenCodeProvider) and c_reg_override.plan == "zen"

    # 4. provider_failover_classifier.py
    for exc_msg, expected_reason in (
        (
            APIStatusError(status=429, message="FreeUsageLimitError: Free models work in OpenCode"),
            FailoverReason.MODEL_ENTITLEMENT,
        ),
        (
            APIStatusError(status=429, message="provider.free-limit: Free tier blocked"),
            FailoverReason.MODEL_ENTITLEMENT,
        ),
        (
            APIStatusError(
                status=429,
                message="provider.free-limit: Internal error: Free usage limit reached. Connect a provider or subscribe to OpenCode Go.",
                body='{"errorName":"provider.free-limit","retryAfterMs":60000}',
            ),
            FailoverReason.MODEL_ENTITLEMENT,
        ),
        (
            APIStatusError(status=403, message="EntitlementError: OpenCode Go subscription required"),
            FailoverReason.MODEL_ENTITLEMENT,
        ),
        (
            APIStatusError(status=403, message="OpenCode model 'big-pickle' blocked by zdr_only policy"),
            FailoverReason.MODEL_ENTITLEMENT,
        ),
        (
            APIStatusError(status=400, message="provider.invalid-request: Model is unavailable"),
            FailoverReason.MODEL_NOT_FOUND,
        ),
        (
            APIStatusError(status=400, message="MissingSessionID: x-opencode-session required"),
            FailoverReason.INVALID_REQUEST,
        ),
    ):
        reason, _ = classify_error(exc_msg)
        assert reason == expected_reason


def test_discovery_diagnostics_doctor_cli_auth_and_adapter_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. ProfileApplicator detects local opencode binary without API key
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/opencode" if name == "opencode" else None)
    avail = ProfileApplicator.detect_available_providers(env_dict={})
    assert avail["opencode"] is True

    # 2. auth.probe_opencode_cli_readiness (present & missing)
    monkeypatch.setattr(
        "monika.infrastructure.providers.opencode.acp_sandbox.find_opencode_binary",
        lambda _p=None: None,
    )
    assert auth_pkg.probe_opencode_cli_readiness() == {"binary": None, "version": None, "v2_ready": False}

    monkeypatch.setattr(
        "monika.infrastructure.providers.opencode.acp_sandbox.find_opencode_binary",
        lambda _p=None: "/usr/bin/opencode",
    )
    monkeypatch.setattr(
        "monika.infrastructure.providers.opencode.acp_sandbox.probe_opencode_cli_version",
        lambda _b, timeout=2.0: (True, "2.4.2"),
    )
    assert auth_pkg.probe_opencode_cli_readiness() == {
        "binary": "/usr/bin/opencode",
        "version": "2.4.2",
        "v2_ready": True,
    }

    # 3. InfrastructureDiagnosticsRuntimeAdapter populates opencode_cli_* fields
    monkeypatch.setattr(auth_pkg, "find_agy_binary", lambda: None)
    monkeypatch.setattr(auth_pkg, "get_oauth_tokens", lambda _p: None)
    monkeypatch.setattr(auth_pkg, "get_codex_cli_auth_path", lambda: "/nonexistent/codex.json")
    snap = InfrastructureDiagnosticsRuntimeAdapter().inspect_cli_auth_providers()
    assert snap.opencode_cli_v2_ready is True and snap.opencode_cli_version == "2.4.2"

    # 4. SystemDoctor reports OPENCODE_CLI OK and WARN
    from monika.application.diagnostics.doctor import SystemDoctor

    doc = SystemDoctor(live_probes=False)
    fake_port = SimpleNamespace(
        inspect_cli_auth_providers=lambda: AuthCliDiagnosticsSnapshot(
            opencode_cli_binary="/usr/bin/opencode",
            opencode_cli_version="2.4.2",
            opencode_cli_v2_ready=True,
        )
    )
    with (
        patch("monika.application.bootstrap.resolve_port", return_value=fake_port),
        patch("monika.core.security.credential_vault.vault.get_secret", return_value=None),
        patch("shutil.which", return_value=None),
        patch.dict("os.environ", {}, clear=True),
    ):
        doc.check_credentials({})
    assert any(r.name == "OPENCODE_CLI" and r.status == "OK" for r in doc.diagnostics)

    doc_warn = SystemDoctor(live_probes=False)
    fake_port_v1 = SimpleNamespace(
        inspect_cli_auth_providers=lambda: AuthCliDiagnosticsSnapshot(
            opencode_cli_binary="/usr/bin/opencode",
            opencode_cli_version="1.8.0",
            opencode_cli_v2_ready=False,
        )
    )
    with (
        patch("monika.application.bootstrap.resolve_port", return_value=fake_port_v1),
        patch("monika.core.security.credential_vault.vault.get_secret", return_value=None),
        patch("shutil.which", return_value=None),
        patch.dict("os.environ", {}, clear=True),
    ):
        doc_warn.check_credentials({})
    assert any(r.name == "OPENCODE_CLI" and r.status == "WARN" for r in doc_warn.diagnostics)

    # 5. CLI auth_ctrl show_auth_status all OpenCode combinations + probe exception
    from monika.interfaces.cli.commands import auth_ctrl, auth_providers

    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    for key_val, probe_val in (
        ("oc_sk_1", {"v2_ready": True, "version": "2.4.2"}),
        (None, {"v2_ready": True, "version": "2.4.2"}),
        (None, {"v2_ready": False, "version": None}),
        (None, RuntimeError("probe boom")),
    ):
        probe_mock = (
            MagicMock(side_effect=probe_val) if isinstance(probe_val, Exception) else MagicMock(return_value=probe_val)
        )
        with (
            patch(
                "monika.interfaces.cli.commands.auth_ctrl.vault.get_secret",
                side_effect=lambda k, kv=key_val: kv if k == "OPENCODE_API_KEY" else None,
            ),
            patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts", return_value=[]),
            patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value=None),
            patch(
                "monika.interfaces.cli.commands.auth_ctrl.check_antigravity_bridge_health",
                return_value={"running": False},
            ),
            patch("monika.interfaces.cli.commands.auth_ctrl.is_antigravity_installed", return_value=False),
            patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=None),
            patch("monika.interfaces.cli.commands.auth_ctrl.probe_opencode_cli_readiness", probe_mock),
        ):
            assert auth_ctrl.show_auth_status() == 0

    # 6. CLI login_opencode 403 -> Console PAYG 200 fallback & Console failure
    class _FakeResp200:
        status = 200

        def __enter__(self) -> _FakeResp200:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    class _FakeResp204(_FakeResp200):
        status = 204

    calls_403_ok = {"n": 0}

    def _urlopen_403_then_200(_req: Any, timeout: float = 10) -> Any:
        del timeout
        calls_403_ok["n"] += 1
        if calls_403_ok["n"] == 1:
            raise urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO())
        return _FakeResp200()

    with (
        patch("urllib.request.urlopen", side_effect=_urlopen_403_then_200),
        patch("monika.interfaces.cli.commands.auth_ctrl.vault.set_secret") as mock_set,
        patch("monika.interfaces.cli.commands.auth_ctrl.save_oauth_tokens") as mock_save,
    ):
        assert auth_providers.login_opencode(api_key="oc_sk_console", no_input=True) == 0
        mock_set.assert_called_once()
        assert mock_save.call_args[0][1]["source"] == "opencode_console_payg"

    calls_403_204 = {"n": 0}

    def _urlopen_403_then_204(_req: Any, timeout: float = 10) -> Any:
        del timeout
        calls_403_204["n"] += 1
        if calls_403_204["n"] == 1:
            raise urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO())
        return _FakeResp204()

    with patch("urllib.request.urlopen", side_effect=_urlopen_403_then_204):
        assert auth_providers.login_opencode(api_key="oc_sk_console", no_input=True) == 1

    calls_403_err = {"n": 0}

    def _urlopen_403_then_fail(_req: Any, timeout: float = 10) -> Any:
        del timeout
        calls_403_err["n"] += 1
        if calls_403_err["n"] == 1:
            raise urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO())
        raise OSError("console unreachable")

    with patch("urllib.request.urlopen", side_effect=_urlopen_403_then_fail):
        assert auth_providers.login_opencode(api_key="oc_sk_console", no_input=True) == 1

    # 7. SqlAlchemyOrchestratorRepository.close_http_client_pools shuts down OpenCode ACP worker
    import asyncio

    called_shutdown = {"n": 0}
    monkeypatch.setattr(
        "monika.infrastructure.providers.opencode.acp_worker.shutdown_shared_opencode_acp_worker",
        lambda: called_shutdown.__setitem__("n", called_shutdown["n"] + 1),
    )
    monkeypatch.setattr(
        "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
        classmethod(lambda cls: SimpleNamespace(close_all=AsyncMock())),
    )
    asyncio.run(SqlAlchemyOrchestratorRepository().close_http_client_pools())
    assert called_shutdown["n"] == 1


@pytest.mark.asyncio
async def test_opencode_systemone_native_decision_parity_and_failover(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify full native Decision Model parity (decide, supports_native_decisions, generate_content, 429, failover)."""
    from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError
    from monika.infrastructure.providers.capabilities import get_model_capabilities
    from monika.infrastructure.providers.circuit_breaker import EndpointBlackhole, ProviderCircuitBreaker
    from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper

    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.setattr("monika.infrastructure.providers.opencode.client.vault.get_secret", lambda _k: None)
    monkeypatch.setattr(
        "monika.infrastructure.providers.failover.slot_runner.try_rotate_api_key", lambda *_a, **_kw: False
    )
    monkeypatch.setattr("monika.infrastructure.providers.failover.slot_runner.asyncio.sleep", AsyncMock())
    EndpointBlackhole.reset()
    ProviderCircuitBreaker.reset()

    # 1. Explicit capabilities_catalog.json entry for jev-1.13-free
    jev_caps = get_model_capabilities("opencode/jev-1.13-free")
    assert jev_caps.supports_native_decisions is True
    assert jev_caps.supports_tool_choice is False
    assert jev_caps.max_output_tokens == 4096

    # 2. supports_native_decisions & fail-closed guards on decide() + generate_content()
    p_jev = OpenCodeProvider(model="opencode/jev-1.13-free", confidence_threshold=0.75)
    p_chat = OpenCodeProvider(model="opencode/deepseek-v4.1-flash-free", acp_worker=SimpleNamespace())
    assert p_jev.supports_native_decisions is True
    assert p_chat.supports_native_decisions is False

    with pytest.raises(NotImplementedError):
        await p_chat.decide(state="hi", questions={"ok": {"type": "noul", "instructions": "ok?"}})

    with pytest.raises(ValueError, match="non-empty typed questions"):
        await p_jev.decide(state="hi", questions={})

    with pytest.raises(ValueError, match="non-empty input state"):
        await p_jev.decide(state="", questions={"ok": {"type": "noul", "instructions": "ok?"}})

    with pytest.raises(NotImplementedError, match="requires decision_questions or response_schema"):
        await p_jev.generate_content(system_prompt="sys", user_message="plain text")

    # Non-systemone generate_content delegates cleanly to BaseLLMClient.generate_content
    monkeypatch.setattr(p_chat, "generate", AsyncMock(return_value="chat-text"))
    assert await p_chat.generate_content(system_prompt="s", user_message="u") == "chat-text"

    # 3. dispatch_systemone HTTP 429 -> RateLimitError (with valid Retry-After, invalid Retry-After, and absent header)
    class _Sys1Resp:
        def __init__(self, status: int, payload: Any = None, text: str = "", headers: dict[str, str] | None = None):
            self.status = status
            self._payload = payload or {}
            self._text = text
            self.headers = headers or {}

        async def __aenter__(self) -> _Sys1Resp:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

        async def json(self) -> Any:
            return self._payload

        async def text(self) -> str:
            return self._text

    low_conf_payload = {
        "model": "jev-1.13-free",
        "answers": {"direction": {"type": "choice", "choice": "BULLISH", "confidence": 0.55}},
        "usage": {"input_tokens": 10, "output_tokens": 1, "cost": 0},
    }
    high_conf_payload = {
        "model": "jev-1.13-free",
        "answers": {
            "direction": {
                "type": "choice",
                "choice": "BULLISH",
                "confidence": 0.94,
                "probabilities": {"BULLISH": 0.94, "BEARISH": 0.06},
            }
        },
        "usage": {"input_tokens": 12, "output_tokens": 1, "cost": 0},
    }

    queued_resps = [
        _Sys1Resp(429, text="rate limited", headers={"Retry-After": "12.5"}),
        _Sys1Resp(429, text="rate limited bad ra", headers={"Retry-After": "not-a-float"}),
        _Sys1Resp(200, payload=low_conf_payload),
        _Sys1Resp(200, payload=high_conf_payload),
        _Sys1Resp(200, payload=high_conf_payload),
        _Sys1Resp(200, payload=high_conf_payload),
        _Sys1Resp(200, payload=high_conf_payload),
        _Sys1Resp(200, payload=high_conf_payload),
    ]
    fake_session = SimpleNamespace(post=lambda *_a, **_kw: queued_resps.pop(0))
    monkeypatch.setattr(
        alt_transports.HttpClientFactory,
        "get_instance",
        classmethod(lambda cls: SimpleNamespace(get_session=AsyncMock(return_value=fake_session))),
    )
    monkeypatch.setattr(p_jev, "_save_token_usage", AsyncMock())

    with pytest.raises(RateLimitError) as ei_rl1:
        await p_jev.decide(state="gold up", questions=[{"name": "ok", "type": "boolean", "instructions": "up?"}])
    assert ei_rl1.value.status == 429 and ei_rl1.value.retry_after == 12.5

    with pytest.raises(RateLimitError) as ei_rl2:
        await p_jev.decide(state="gold up", questions={"ok": {"type": "noul", "instructions": "up?"}})
    assert ei_rl2.value.status == 429 and ei_rl2.value.retry_after is None

    # 4. reject_low_confidence escalation vs normal return + generate_content JSON + None return
    dir_schema = {
        "type": "object",
        "properties": {"direction": {"type": "string", "enum": ["BULLISH", "BEARISH"]}},
        "required": ["direction"],
    }
    assert await p_jev.classify_json("gold", schema=dir_schema, min_confidence=0.80, reject_low_confidence=True) is None
    gc_json = await p_jev.generate_content(
        system_prompt="sys",
        user_message="gold rallied",
        decision_questions={
            "direction": {"type": "choice", "instructions": "dir?", "criteria": {"BULLISH": "up", "BEARISH": "down"}}
        },
    )
    assert gc_json is not None and json.loads(gc_json)["direction"] == "BULLISH"
    assert (
        await p_jev.generate_content(system_prompt="sys", user_message="gold", response_schema={"type": "array"})
        is None
    )

    # 5. Real FallbackClientWrapper failover: gemini-decision-1 (429) -> opencode/jev-1.13-free -> gemini-3.5-flash-lite
    failing_gem_decision = SimpleNamespace(
        provider_name="gemini",
        model="gemini-decision-1",
        supports_native_decisions=True,
        decide=AsyncMock(side_effect=RateLimitError("429 quota exhausted", status=429)),
        classify_json=AsyncMock(side_effect=RateLimitError("429 quota exhausted", status=429)),
        generate_content=AsyncMock(side_effect=RateLimitError("429 quota exhausted", status=429)),
    )
    gen_fallback_client = SimpleNamespace(
        provider_name="gemini",
        model="gemini-3.5-flash-lite",
        supports_native_decisions=False,
        classify_json=AsyncMock(return_value={"items": [{"impact": "HIGH"}]}),
    )

    fb_settings = {
        "llm": {
            "providers": {
                "gemini": {"enabled": True},
                "opencode": {
                    "enabled": True,
                    "plan": "go",
                    "transport": "auto",
                    "base_url": "https://opencode.ai/inference/go/openai/v1",
                },
            },
            "model_catalog": {
                "gemini-decision-1": {"provider": "gemini"},
                "opencode/jev-1.13-free": {"provider": "opencode"},
                "gemini-3.5-flash-lite": {"provider": "gemini"},
            },
            "task_roles": {},
        }
    }
    factory = LLMFactory(fb_settings)
    real_jev_client = OpenCodeProvider(model="opencode/jev-1.13-free", settings=fb_settings)
    monkeypatch.setattr(real_jev_client, "_save_token_usage", AsyncMock())
    monkeypatch.setattr(
        factory,
        "_create_client_instance",
        lambda m, *_a, **_kw: (
            failing_gem_decision
            if m == "gemini-decision-1"
            else (real_jev_client if m == "opencode/jev-1.13-free" else gen_fallback_client)
        ),
    )
    wrapper = FallbackClientWrapper(
        factory=factory,
        primary="gemini-decision-1",
        fallbacks=["opencode/jev-1.13-free", "gemini-3.5-flash-lite"],
        role_config={"max_tokens": 2048, "temperature": 0.0, "thinking": "none"},
        task_role="news_classification",
    )

    # 5a. decide() failover preserves native DecisionResponse
    dec_res = await wrapper.decide(
        state={"title": "Gold surges"},
        questions={
            "direction": {"type": "choice", "instructions": "dir?", "criteria": {"BULLISH": "up", "BEARISH": "down"}}
        },
    )
    assert dec_res is not None and dec_res.answers["direction"].choice == "BULLISH"

    # 5b. classify_json(decision_questions=...) failover keeps native probabilities (NOT stripped by payload_adapter!)
    cls_res = await wrapper.classify_json(
        "Gold surges",
        decision_questions={
            "direction": {"type": "choice", "instructions": "dir?", "criteria": {"BULLISH": "up", "BEARISH": "down"}}
        },
    )
    assert cls_res is not None
    assert cls_res["direction"] == "BULLISH"
    assert cls_res["_confidence"] == 0.94
    assert cls_res["_is_high_confidence"] is True
    assert cls_res["model_used"] == "opencode/jev-1.13-free"

    # 5c. generate_content(decision_questions=...) failover succeeds via OpenCode System One
    gc_fb = await wrapper.generate_content(
        system_prompt="sys",
        user_message="Gold surges",
        decision_questions={
            "direction": {"type": "choice", "instructions": "dir?", "criteria": {"BULLISH": "up", "BEARISH": "down"}}
        },
    )
    assert gc_fb is not None and json.loads(gc_fb)["direction"] == "BULLISH"

    # 5d. Array schema in classify_json skips BOTH decision-only slots and falls directly to gemini-3.5-flash-lite
    arr_res = await wrapper.classify_json(
        "Classify batch",
        schema={"type": "array", "items": {"type": "object"}},
    )
    assert arr_res is not None and arr_res["items"] == [{"impact": "HIGH"}]
    assert arr_res["model_used"] == "gemini-3.5-flash-lite"
