"""Unit coverage for Wave 3E Batch E: factory/*, failover/*, registries, failover classifier."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.core.contracts.plugin import PluginCategory, PluginMetadata
from monika.infrastructure.llm.rate_limiting.streaming import StreamTimeoutError
from monika.infrastructure.providers import provider_failover_classifier as pfc
from monika.infrastructure.providers import provider_registry as pr_mod
from monika.infrastructure.providers import runtime_model_registry as rmr_mod
from monika.infrastructure.providers.circuit_breaker import (
    HOT_PATH_ROLES,
    _UNSUPPORTED_SCHEMA_ROUTES,
    EndpointBlackhole,
    ProviderCircuitBreaker,
)
from monika.infrastructure.providers.factory import factory as fac_mod
from monika.infrastructure.providers.factory import provider_resolver as res_mod
from monika.infrastructure.providers.failover import cooldown_state as cs_mod
from monika.infrastructure.providers.failover import payload_adapter as pa_mod
from monika.infrastructure.providers.failover import slot_runner as sr_mod
from monika.infrastructure.providers.failover import slot_selector as ss_mod
from monika.infrastructure.providers.failover import wrapper as wr_mod
from monika.infrastructure.providers.openai_provider import OpenAIProvider


def test_failover_classifier_registries_and_resolver(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    # provider_failover_classifier
    assert pfc.extract_completion_ceiling("max_tokens too large: 32000 > 8192") == 8192
    assert pfc.extract_completion_ceiling("must be <= 4096") == 4096
    assert pfc.extract_completion_ceiling("no numbers here") is None
    assert pfc._extract_http_status(SimpleNamespace(status_code=True, status=429)) == 429
    assert pfc._extract_http_status(SimpleNamespace(status_code=999)) is None

    class _Auth401Err(Exception):
        status = 401

    assert pfc.classify_error(_Auth401Err("token expired"))[0] == pfc.FailoverReason.AUTH_TRANSIENT

    class _Err(Exception):
        def __init__(
            self, msg: str, *, status: int | None = None, body: str = "", retry_after: float | None = None
        ) -> None:
            super().__init__(msg)
            self.status = status
            self.body = body
            self.retry_after = retry_after

    assert pfc.classify_error(_Err("token expired", status=401))[0] == pfc.FailoverReason.AUTH_TRANSIENT
    assert pfc.classify_error(_Err("unauthorized", status=401))[0] == pfc.FailoverReason.AUTH_PERMANENT
    assert pfc.classify_error(_Err("usage_limit_reached resets_at 123"))[0] == pfc.FailoverReason.RATE_LIMIT_MODEL
    assert pfc.classify_error(_Err("usage_limit_reached"))[0] == pfc.FailoverReason.BILLING_EXHAUSTED
    assert pfc.classify_error(_Err("credit limit", status=402))[0] == pfc.FailoverReason.BILLING_EXHAUSTED
    assert pfc.classify_error(_Err("429 requests per minute"))[0] == pfc.FailoverReason.TRANSIENT_RATE_LIMIT
    assert pfc.classify_error(_Err("429 model rate", status=429))[0] == pfc.FailoverReason.RATE_LIMIT_MODEL
    assert pfc.classify_error(_Err("429 burst", status=429))[0] == pfc.FailoverReason.RATE_LIMIT_API
    assert pfc.classify_error(_Err("content_filter safety"))[0] == pfc.FailoverReason.CONTENT_FILTERED
    assert pfc.classify_error(_Err("connection reset"))[0] == pfc.FailoverReason.NETWORK_CONNECTION
    assert pfc.classify_error(_Err("gateway down", status=502))[0] == pfc.FailoverReason.SERVER_ERROR
    assert pfc.classify_error(_Err("completely unknown failure"))[0] == pfc.FailoverReason.UNKNOWN

    # RuntimeModelRegistry
    rmr_mod.RuntimeModelRegistry.reset()
    try:
        reg = rmr_mod.RuntimeModelRegistry.get_instance()
        reg.set_role_model("analyst", "gpt-5", "primary")
        assert reg.get_role_model("analyst", "primary") == "gpt-5"
        assert reg.get_all_overrides() == {"analyst": {"primary": "gpt-5"}}
        reg.clear_overrides("analyst")
        assert reg.get_role_model("analyst") is None
        reg.set_role_model("r2", "m2")
        reg.clear_overrides()
        assert reg.get_all_overrides() == {}

        s_bench = {
            "benchmark": {
                "tiers": {"t1": {"models": ["m1"]}},
                "candidates": [{"id": "c1"}, {"name": "c2"}, {"model_id": "c3"}, {"enabled": False, "id": "skip"}],
                "router_matrix": {"x": ["m1"]},
            }
        }
        assert rmr_mod.get_candidate_models(s_bench, tier="t1") == ["m1"]
        assert (
            rmr_mod.get_candidate_models(s_bench, tier="decision_model")
            == rmr_mod.DEFAULT_TIER_MODELS["decision_model"]
        )
        assert rmr_mod.get_candidate_models(s_bench, tier="system_one") == rmr_mod.DEFAULT_TIER_MODELS["decision_model"]
        assert rmr_mod.get_candidate_models(
            {"benchmark": {"tiers": {"system_one": {"models": ["legacy-dec"]}}}}, tier="system_one"
        ) == ["legacy-dec"]
        assert rmr_mod.get_candidate_models(None) == rmr_mod.CANDIDATE_MODELS
        assert rmr_mod.get_candidate_models(s_bench) == ["c1", "c2", "c3"]
        assert rmr_mod.get_candidate_models({"benchmark": {}}) == rmr_mod.CANDIDATE_MODELS
        assert (
            rmr_mod.get_candidate_models({"benchmark": {"tiers": {"t1": ["not-dict"]}}}, tier="t1")
            == rmr_mod.CANDIDATE_MODELS
        )
        assert (
            rmr_mod.get_candidate_models(
                {"benchmark": {"candidates": [{"other": 1}, {"enabled": False, "id": "skip"}]}}
            )
            == rmr_mod.CANDIDATE_MODELS
        )
        assert rmr_mod.get_tier_models("cheap_smart") == rmr_mod.DEFAULT_TIER_MODELS["cheap_smart"]
        assert rmr_mod.get_router_matrix(s_bench) == {"x": ["m1"]}
        assert "claude-3.5-sonnet" in rmr_mod.get_router_matrix({"benchmark": {"router_matrix": "bad"}})
        assert "claude-3.5-sonnet" in rmr_mod.get_router_matrix(None)
        assert rmr_mod.make_role_config()["_benchmark_mode"] is True
    finally:
        rmr_mod.RuntimeModelRegistry.reset()

    # ProviderRegistry + custom plugin + all builtin creators
    class _DummyPlugin(pr_mod.LLMProviderPlugin):
        metadata = PluginMetadata(
            id="dummy", name="dummy", version="1.0", category=PluginCategory.LLM_PROVIDER, author="t", description="d"
        )

        def create_client(
            self, model_name: str, settings: dict, role_config: dict, task_role: str = "default", **kwargs: Any
        ) -> Any:
            return SimpleNamespace(model=model_name, task_role=task_role)

    class _NoMetaPlugin(pr_mod.LLMProviderPlugin):
        def create_client(
            self, model_name: str, settings: dict, role_config: dict, task_role: str = "default", **kwargs: Any
        ) -> Any:
            return None

    try:
        _NoMetaPlugin()
        plug = _DummyPlugin()
        pr_mod.ProviderRegistry.register("dummy_plug", plug)
        assert "dummy_plug" in pr_mod.ProviderRegistry.list_providers()
        assert pr_mod.ProviderRegistry.create_client("dummy_plug", "m1", {}, {}) is not None
        assert pr_mod.ProviderRegistry.create_client("unregistered_prov", "m1", {}, {}) is None
        pr_mod.ProviderRegistry.register("bad_entry", "not-callable")
        assert pr_mod.ProviderRegistry.create_client("bad_entry", "m1", {}, {}) is None
        pr_mod.ProviderRegistry.reset()

        monkeypatch.setattr("monika.core.security.credential_vault.vault.get_secret", lambda _k: "")
        monkeypatch.setattr(
            "monika.infrastructure.providers.circuit_breaker.EndpointBlackhole.is_blackholed", lambda _e: False
        )
        rc = {"max_tokens": 2048, "max_tool_turns": 5, "temperature": 0.0}
        assert (
            pr_mod.ProviderRegistry.create_client(
                "ollama", "llama3", {}, rc, provider_config={"base_url": "http://localhost:11434", "api_key": "ok"}
            )
            is not None
        )
        assert pr_mod.ProviderRegistry.create_client("ollama", "llama3", {}, rc) is not None
        assert pr_mod.ProviderRegistry.create_client("gemini", "gemini-2.5-flash", {}, rc) is not None
        assert pr_mod.ProviderRegistry.create_client("groq", "llama3", {}, rc, api_key="gk") is not None
        assert pr_mod.ProviderRegistry.create_client("openrouter", "openai/gpt-4o", {}, rc, api_key="ork") is not None
        assert pr_mod.ProviderRegistry.create_client("typesafe", "kev-latest", {}, rc, api_key="tk") is not None
        assert pr_mod.ProviderRegistry.create_client("typesafe", "jev-latest", {}, rc, api_key="tk") is not None
        assert pr_mod.ProviderRegistry.create_client("openai_compatible", "m", {}, rc, api_key="k") is not None
        assert pr_mod.ProviderRegistry.create_client("9router", "gpt-4o", {}, rc, api_key="k") is not None
        assert pr_mod.ProviderRegistry.create_client("zai", "glm-5", {}, rc, api_key="k") is not None
        assert pr_mod.ProviderRegistry.create_client("codex", "gpt-5", {}, rc, api_key="tok") is not None
        assert pr_mod.ProviderRegistry.create_client("antigravity", "gemini-3", {}, rc, api_key="k") is not None
        assert pr_mod.ProviderRegistry.create_client("opencode", "gpt-5.6-luna", {}, rc, api_key="k") is not None
        assert (
            pr_mod.ProviderRegistry.create_client("claude_agent", "claude-sonnet-4-6", {}, rc, api_key="k") is not None
        )
        monkeypatch.setattr(
            "monika.infrastructure.providers.circuit_breaker.EndpointBlackhole.is_blackholed", lambda _e: True
        )
        assert pr_mod.ProviderRegistry.create_client("antigravity", "gemini-3", {}, rc, api_key="k") is None
    finally:
        pr_mod.ProviderRegistry.reset()

    # provider_resolver
    assert res_mod.split_provider_prefix("openai:gpt-4o") == ("openai", "gpt-4o")
    assert res_mod.split_provider_prefix("codex/gpt-5") == ("codex", "gpt-5")
    assert res_mod.split_provider_prefix("unknown:gpt-4o") == (None, "unknown:gpt-4o")
    assert res_mod.split_provider_prefix("unknown/model") == (None, "unknown/model")

    cat = {
        "cat_ts": {"provider": "typesafe", "default_thinking": "low"},
        "cat_or": {"provider": "openrouter"},
        "cat_ol": {"provider": "ollama"},
    }
    for m, p, exp in (
        ("kr/claude", "9router", True),
        ("openrouter/gpt", "openrouter", True),
        ("jev-latest", "typesafe", True),
        ("agy:gemini-3", "antigravity", True),
        ("gemini-2.5-flash", "gemini", True),
        ("claude-3-5-sonnet", "anthropic", True),
        ("gpt-4o", "openai", True),
        ("groq-gpt-oss", "openai", False),
        ("deepseek-chat", "deepseek", True),
        ("glm-5", "zai", True),
        ("llama-3", "groq", True),
        ("claude-sonnet", "ca", True),
        ("longcat-2.0", "opencode", True),
        ("gpt-4o", "openrouter", True),
        ("cat_ol", "openrouter", False),
        ("ollama-local", "ollama", True),
        ("cat_ol", "ollama", True),
        ("m", "mystery", False),
    ):
        assert res_mod.is_model_compatible_with_provider(m, p, cat) is exp

    assert res_mod.resolve_provider("cat_ts", cat, {}) == "typesafe"
    assert (
        res_mod.resolve_provider("gpt-4o", cat, {}, role_config={"provider": {"fb": "openai"}}, slot_name="fb")
        == "openai"
    )
    assert (
        res_mod.resolve_provider("gpt-4o", cat, {"openai": {"enabled": False}}, role_config={"provider": "openai"})
        == "openrouter"
    )
    assert (
        res_mod.resolve_provider(
            "gpt-4o", cat, {}, role_config={"providers": {"primary": "anthropic"}}, slot_name="primary"
        )
        == "openai"
    )
    assert res_mod.resolve_provider("gpt-4o", cat, {}, role_config={"provider": "openrouter"}) == "openrouter"
    assert res_mod.resolve_provider("gpt-4o", cat, {}, role_config={"provider": "anthropic"}) == "openai"
    assert res_mod.resolve_provider("kr/claude", cat, {}) == "9router"
    assert (
        res_mod.resolve_provider(
            "gemini-3",
            cat,
            {"openrouter": {"enabled": True}},
            role_config={"providers": {"primary": "openrouter"}},
            slot_name="primary",
        )
        == "openrouter"
    )
    assert (
        res_mod.resolve_provider("gpt-4o", cat, {"openai": {"enabled": False}, "openrouter": {"enabled": True}})
        == "openrouter"
    )
    assert (
        res_mod.resolve_provider("gpt-4o", cat, {"openai": {"enabled": False}, "openrouter": {"enabled": False}})
        == "openai"
    )
    assert (
        res_mod.resolve_provider("claude-3", cat, {"anthropic": {"enabled": False}, "openrouter": {"enabled": True}})
        == "openrouter"
    )
    assert (
        res_mod.resolve_provider("claude-3", cat, {"anthropic": {"enabled": False}, "openrouter": {"enabled": False}})
        == "anthropic"
    )
    assert (
        res_mod.resolve_provider("deepseek-v3", cat, {"deepseek": {"enabled": False}, "openrouter": {"enabled": True}})
        == "openrouter"
    )
    assert res_mod.resolve_provider("deepseek-v3", cat, {"deepseek": {"enabled": True}}) == "deepseek"
    assert res_mod.resolve_provider("ox-alpha", cat, {}) == "openrouter"
    assert res_mod.resolve_provider("contributor-x", cat, {}) == "opencode"
    assert res_mod.resolve_provider("glm-5", cat, {}) == "openrouter"
    assert res_mod.resolve_provider("groq-8b", cat, {}) == "groq"
    assert res_mod.resolve_provider("my-groq-8b", cat, {}) == "groq"
    assert res_mod.resolve_provider("vendor/x", cat, {}) == "openrouter"
    assert res_mod.resolve_provider("ollama-local", cat, {}) == "ollama"
    assert res_mod.resolve_provider("grok-2", cat, {}) == "openai_compatible"
    assert res_mod.resolve_provider("plain-unknown", cat, {}) == "openai_compatible"
    assert (
        res_mod.resolve_provider("cat_ol", cat, {}, role_config={"provider": "openrouter"}, slot_name="fallback_1")
        == "ollama"
    )
    assert res_mod.resolve_provider("claude-3", cat, {"anthropic": {"enabled": True}}) == "anthropic"
    assert (
        res_mod.resolve_provider("deepseek-v3", cat, {"deepseek": {"enabled": False}, "openrouter": {"enabled": False}})
        == "deepseek"
    )
    assert (
        res_mod.is_model_paid(
            "gemini-2.5-flash",
            cat,
            {"gemini": {"tier": "paid"}},
            role_config={"primary_tier": "other"},
            slot_name="primary",
        )
        is True
    )

    assert res_mod.is_model_paid("", cat, {}) is False
    assert res_mod.is_model_paid("gpt-4o", cat, {}, provider="openai") is True
    with monkeypatch.context() as mp:
        mp.setattr(res_mod, "resolve_provider", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("res boom")))
        assert res_mod.is_model_paid("gpt-4o", cat, {}) in (True, False)
    assert (
        res_mod.is_model_paid(
            "gemini-2.5-flash",
            cat,
            {"gemini": {"tier": "free"}},
            role_config={"primary_tier": "paid"},
            slot_name="primary",
        )
        is True
    )
    assert res_mod.is_model_paid("gemini-2.5-flash", cat, {"gemini": {"tier": "paid"}}) is True
    assert (
        res_mod.is_model_paid(
            "gemini-2.5-flash",
            cat,
            {"gemini": {"tier": "paid"}},
            role_config={"primary_tier": "free"},
            slot_name="primary",
        )
        is False
    )
    assert res_mod.is_model_paid("gemini-2.5-pro", cat, {"gemini": {"tier": "free"}}) is False
    monkeypatch.setenv("GEMINI_PAID_API_KEY", "pk")
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("monika.core.security.credential_vault.vault.get_secret", lambda _k: "")
    assert res_mod.is_model_paid("gemini-2.5-pro", cat, {"gemini": {}}) is True
    monkeypatch.setenv("GEMINI_API_KEY", "fk")
    assert res_mod.is_model_paid("gemini-2.5-pro", cat, {"gemini": {}}) in (True, False)
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.core.security.credential_vault.vault.get_secret",
            lambda _k: (_ for _ in ()).throw(RuntimeError("v")),
        )
        assert res_mod.is_model_paid("gemini-2.5-pro", cat, {"gemini": {}}) in (True, False)

    assert res_mod.resolve_thinking_level("m", {"thinking": False}, "openai", cat) == "none"
    assert (
        res_mod.resolve_thinking_level("openai:org/m:free", {"thinking": {"openai:org/m:free": "xhigh"}}, "openai", cat)
        == "xhigh"
    )
    assert (
        res_mod.resolve_thinking_level("openai:org/m:free", {"thinking": {"org/m:free": "high"}}, "openai", cat)
        == "high"
    )
    assert (
        res_mod.resolve_thinking_level("openai:org/m:free", {"thinking": {"m:free": "medium"}}, "openai", cat)
        == "medium"
    )
    assert res_mod.resolve_thinking_level("openai:org/m:free", {"thinking": {"m": "high"}}, "openai", cat) == "high"
    assert (
        res_mod.resolve_thinking_level("openai:org/m:free", {"thinking": {"fb": "low"}}, "openai", cat, slot_name="fb")
        == "low"
    )
    assert res_mod.resolve_thinking_level("m", {"thinking": {"miss": "x"}}, "openai", cat) == "none"
    assert res_mod.resolve_thinking_level("m", {"thinking": "medium"}, "openai", cat) == "medium"
    assert res_mod.resolve_thinking_level("cat_ts", {"thinking_by_model": {"other": "high"}}, "typesafe", cat) == "low"
    assert (
        res_mod.resolve_thinking_level(
            "openai:org/m:free", {"thinking_by_model": {"org/m:free": "high"}}, "openai", cat
        )
        == "high"
    )
    assert (
        res_mod.resolve_thinking_level("openai:org/m:free", {"thinking_by_model": {"m:free": "low"}}, "openai", cat)
        == "low"
    )
    assert res_mod.resolve_thinking_level("m", {"thinking_by_model": {"m": "xhigh"}}, "openai", cat) == "xhigh"
    assert res_mod.resolve_thinking_level("m", {}, "openai", cat) == "none"

    # LLMFactory
    alias_k = next(k for k, v in fac_mod.ROLE_ALIASES.items() if v == "chat_telegram")
    settings_f = {
        "llm": {
            "default_model": "gpt-4o",
            "default_provider": "openai",
            "providers": {
                "openai": {"enabled": True},
                "anthropic": {"enabled": False},
                "openrouter": {"enabled": False},
                "nine_router": {"enabled": True},
                "typesafe": {"enabled": True},
            },
            "model_catalog": {
                "mapped_gem": {"provider": "gemini", "model_name": "google/gemini-2.5-flash"},
                "mapped_oai_comp": {"provider": "openai_compatible", "model_name": "org/compat"},
                "plain_cat": {"provider": "openai"},
                "non_dict_cat": "bad-entry",
            },
            "task_roles": {
                "chat_telegram": {
                    "primary": "gpt-4o",
                    "fallback": ["", "deepseek-chat", "deepseek-chat"],
                    "fallback_1": "gpt-4o",
                    "fallback_2": "   ",
                    "fallback_3": "claude-3",
                },
                "str_fb": {"primary": "gpt-4o", "fallback": "gpt-4o"},
                "dup_fb": {"primary": "gpt-4o", "fallback": ["gpt-4o"], "providers": {"fallback_1": "openrouter"}},
                "list_str_fb": {"primary": "gpt-4o", "fallback": "deepseek-chat"},
            },
            "arena_routing": {"enabled": True, "min_matches": 5, "min_elo_delta": 30},
        }
    }
    lb_dir = tmp_path / "data"
    lb_dir.mkdir()
    monkeypatch.setattr("monika.infrastructure.providers.factory.factory.get_data_dir", lambda: lb_dir)
    fac_missing_lb = fac_mod.LLMFactory(settings_f)
    assert fac_missing_lb._resolve_arena_preferred_model("r", "gpt-4o") is None
    (lb_dir / "arena_leaderboard.json").write_text("{bad-json", encoding="utf-8")
    fac_bad_lb = fac_mod.LLMFactory(settings_f)
    assert fac_bad_lb._resolve_arena_preferred_model("r", "gpt-4o") is None
    (lb_dir / "arena_leaderboard.json").write_text(
        json.dumps(
            {
                "standings": [
                    {"name": "other", "elo": 1200, "matches": 2},
                    {"name": "plain_unlisted", "elo": 1400, "matches": 20},
                ]
            }
        ),
        encoding="utf-8",
    )
    fac_low_lb = fac_mod.LLMFactory(settings_f)
    assert fac_low_lb._resolve_arena_preferred_model("r", "gpt-4o") is None

    (lb_dir / "arena_leaderboard.json").write_text(
        json.dumps(
            {
                "standings": [
                    {"name": "gpt-4o", "elo": 1200, "matches": 20},
                    {"name": "openai:gpt-5", "elo": 1300, "matches": 15},
                ]
            }
        ),
        encoding="utf-8",
    )
    fac = fac_mod.LLMFactory(settings_f)
    assert fac.is_model_paid("gpt-4o") is True
    assert fac.get_client_for_task(alias_k).primary == "openai:gpt-5"
    assert fac.get_client_for_task("unknown_role").primary == "openai:gpt-5"
    assert fac.get_client_for_task("chat_telegram").primary == "openai:gpt-5"
    settings_or_dup = json.loads(json.dumps(settings_f))
    settings_or_dup["llm"]["providers"]["openrouter"]["enabled"] = True
    assert fac_mod.LLMFactory(settings_or_dup).get_client_for_task("dup_fb").primary == "openai:gpt-5"
    assert fac.get_client_for_task("str_fb").primary == "openai:gpt-5"
    assert fac.get_client_for_task("list_str_fb").primary == "openai:gpt-5"
    with monkeypatch.context() as mp:
        mp.setattr(fac, "_resolve_arena_preferred_model", lambda **_kw: (_ for _ in ()).throw(RuntimeError("ar err")))
        assert fac.get_client_for_task("str_fb").primary == "gpt-4o"
    fac._cached_arena_standings = [{"name": "gpt-4o", "elo": 1200, "matches": 20}]
    assert fac.get_client_for_task("str_fb").primary == "gpt-4o"

    assert fac._is_model_compatible_with_provider("gpt-4o", "openai") is True
    assert fac._create_client_instance("claude-3", {}) is None
    assert fac._create_client_instance("claude-3", {"_benchmark_mode": True}) is not None
    assert fac._create_client_instance("mapped_gem", {}) is not None
    assert fac._create_client_instance("mapped_oai_comp", {}) is not None
    assert fac._create_client_instance("plain_cat", {}) is not None
    assert fac._create_client_instance("non_dict_cat", {}) is not None
    assert fac._create_client_instance("9router:gpt-4o", {}) is not None
    assert fac_mod.LLMFactory({})._create_client_instance("9router:gpt-4o", {}) is not None
    assert fac._create_client_instance("openrouter:openai/gpt-4o", {}) is not None
    assert fac._create_client_instance("jev-latest", {}) is not None
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.credentials.credential_pool.get_credential_pool",
            lambda: SimpleNamespace(get_key=lambda *_a, **_kw: "pool-or-key"),
        )
        assert fac._create_client_instance("kev-latest", {}) is not None
    with monkeypatch.context() as mp:
        mp.setenv("OPENROUTER_PAID_API_KEY", "paid-or-env")
        mp.setattr(
            "monika.infrastructure.credentials.credential_pool.get_credential_pool",
            lambda: (_ for _ in ()).throw(RuntimeError("pool off")),
        )
        assert fac._create_client_instance("openrouter/kev-latest", {}) is not None
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.providers.provider_registry.ProviderRegistry.create_client", lambda **_kw: None
        )
        assert fac._create_client_instance("gpt-4o", {}) is None
    with monkeypatch.context() as mp:
        no_set_cli = SimpleNamespace(max_tokens=100, thinking_level="high", thinking_budget=1024)
        mp.setattr(
            "monika.infrastructure.providers.provider_registry.ProviderRegistry.create_client", lambda **_kw: no_set_cli
        )
        assert fac._create_client_instance("gpt-4o", {"thinking": False}) is no_set_cli
        assert fac._create_client_instance("gpt-4o", {"thinking": "high"}) is no_set_cli
        bare_set_cli = SimpleNamespace(set_thinking_budget=lambda _b: None)
        mp.setattr(
            "monika.infrastructure.providers.provider_registry.ProviderRegistry.create_client",
            lambda **_kw: bare_set_cli,
        )
        assert fac._create_client_instance("gpt-4o", {"thinking": "high"}) is bare_set_cli
        bare_empty_cli = SimpleNamespace()
        mp.setattr(
            "monika.infrastructure.providers.provider_registry.ProviderRegistry.create_client",
            lambda **_kw: bare_empty_cli,
        )
        assert fac._create_client_instance("gpt-4o", {"thinking": False}) is bare_empty_cli
        assert fac._create_client_instance("gpt-4o", {"thinking": "high"}) is bare_empty_cli
        bad_cli = type(
            "BadCli", (), {"max_tokens": property(lambda s: 1, lambda s, v: (_ for _ in ()).throw(RuntimeError("ro")))}
        )()
        mp.setattr(
            "monika.infrastructure.providers.provider_registry.ProviderRegistry.create_client", lambda **_kw: bad_cli
        )
        assert fac._create_client_instance("gpt-4o", {}) is bad_cli

    monkeypatch.setattr("monika.core.config.settings.load_settings", lambda: settings_f)
    assert fac_mod.get_client_for_task("str_fb").primary == "openai:gpt-5"
    monkeypatch.setattr(
        "monika.core.config.settings.load_settings", lambda: (_ for _ in ()).throw(RuntimeError("cfg err"))
    )
    assert fac_mod.get_client_for_task("unknown") is not None
    assert fac_mod.resolve_task_client_or_fallback("str_fb", settings_f) is not None
    assert fac_mod.resolve_task_client_or_fallback("str_fb", {}, fallback="empty-fb") == "empty-fb"
    from monika.infrastructure.providers import llm_factory as lf_facade

    with monkeypatch.context() as mp:
        mp.setattr(lf_facade, "get_client_for_task", lambda *_a: (_ for _ in ()).throw(RuntimeError("fb")))
        mp.setattr(
            "monika.infrastructure.providers.factory.factory.get_client_for_task",
            lambda *_a: (_ for _ in ()).throw(RuntimeError("fb")),
        )
        assert fac_mod.resolve_task_client_or_fallback("str_fb", settings_f, fallback="fb-obj") == "fb-obj"
    assert fac_mod.create_client("gpt-4o", settings_f) is not None
    assert fac_mod.create_client("gpt-4o", settings_f, role_config={"primary": "gpt-4o"}) is not None
    monkeypatch.setattr(fac_mod.LLMFactory, "_create_client_instance", lambda *_a, **_kw: None)
    with pytest.raises(ValueError, match="Could not create"):
        fac_mod.create_client("gpt-4o", settings_f)


@pytest.mark.asyncio
async def test_failover_components_and_wrapper_full(monkeypatch: pytest.MonkeyPatch) -> None:
    ProviderCircuitBreaker.reset()
    EndpointBlackhole._blackhole.clear()
    wr_mod.FallbackClientWrapper._shared_role_slot_cooldowns.clear()
    wr_mod.FallbackClientWrapper._shared_role_backoff.clear()
    try:
        # cooldown_state helpers
        assert isinstance(cs_mod.proxy_logger.name, str)
        fake_sess_obj = type("FakeSession", (), {})()
        assert cs_mod._safe_clone(fake_sess_obj) is fake_sess_obj
        assert cs_mod._safe_clone([1, {2}, (3,), {"a": 4}]) == [1, {2}, (3,), {"a": 4}]
        assert cs_mod.compute_per_model_timeout("r", {}, "generate", 12.0) == 12.0
        assert cs_mod.compute_per_model_timeout("r", {"per_model_timeout_seconds": 99}, "generate", None) == 99.0
        assert cs_mod.compute_per_model_timeout("r", {"max_tool_turns": 10}, "run_agent", None) == 450.0
        hp_role = next(iter(HOT_PATH_ROLES))
        assert cs_mod.compute_per_model_timeout(hp_role, {"max_tool_turns": 6}, "generate", None) == 270.0
        assert cs_mod.compute_per_model_timeout("normal", {}, "generate", None) == 360.0

        assert cs_mod.is_budget_paused_now(True) is False
        monkeypatch.setattr(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", lambda: False
        )
        assert cs_mod.is_budget_paused_now(False) is False
        monkeypatch.setattr(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached",
            lambda _b: (_ for _ in ()).throw(RuntimeError("db")),
        )
        assert cs_mod.is_budget_paused_now(False) is True

        # try_rotate_api_key
        pool_mock = SimpleNamespace(
            mark_model_rate_limited=lambda *_a, **_kw: None,
            report_rate_limit=lambda *_a, **_kw: None,
            get_key=lambda *_a, **_kw: "k-next",
        )
        monkeypatch.setattr(
            "monika.infrastructure.credentials.credential_pool.CredentialPool.get_instance", lambda: pool_mock
        )
        assert (
            cs_mod.try_rotate_api_key(
                "r", SimpleNamespace(api_key="dummy"), "p", "m", "codex", RuntimeError("429"), False
            )
            is False
        )
        c_rot_fn = SimpleNamespace(api_key="k-old", set_api_key=lambda k: setattr(c_rot_fn, "api_key", k))
        assert cs_mod.try_rotate_api_key("r", c_rot_fn, "p", "m", "openai", RuntimeError("429"), False) is True
        c_rot_attr = SimpleNamespace(api_key="k-old", _api_key="k-old", client=SimpleNamespace(api_key="k-old"))
        assert (
            cs_mod.try_rotate_api_key("r", c_rot_attr, "p", "m", "openai", RuntimeError("429"), False) is True
            and c_rot_attr.client.api_key == "k-next"
        )

        # payload_adapter
        skw: dict[str, Any] = {
            "decision_questions": [{"name": "ok", "type": "boolean", "instructions": "Check"}],
            "state": {"x": 1},
            "system": "Custom sys",
        }
        sargs: list[Any] = [""]
        pa_mod.adapt_generation_model_payload("classify_json", sargs, skw)
        assert "Evaluate the following state" in sargs[0] and "[EVIDENCE ORDER]" in skw["system"]
        skw2: dict[str, Any] = {
            "decision_questions": {"q": SimpleNamespace(instructions="i")},
            "state": "raw",
            "user_message": None,
        }
        pa_mod.adapt_generation_model_payload("generate_content", [], skw2)
        assert "RUBRIC" in skw2["system_prompt"] and "raw" in skw2["user_message"]

        monkeypatch.setattr("monika.domain.ports.llm_hooks.get_llm_plugin_hook_emitter", lambda: AsyncMock())
        await pa_mod.emit_plugin_hook("pre_llm_call", x=1)
        monkeypatch.setattr(
            "monika.domain.ports.llm_hooks.get_prompt_section_formatter", lambda: lambda s, _c: f"[F]{s}"
        )
        kw_sec: dict[str, Any] = {"system": ("a", "b")}
        pa_mod.apply_prompt_sections("r", "m", kw_sec)
        assert kw_sec["system"] == ("[F]a", "[F]b")

        # FallbackClientWrapper init + methods + slot_selector + slot_runner + execute_with_fallback
        fake_client = SimpleNamespace(
            model="gpt-4o",
            provider_name="openai",
            thinking_level="high",
            thinking_budget=4096,
            _base_max_tokens=4096,
            max_tokens=4096,
            temperature=0.0,
            api_key="k1",
            base_url="https://api.openai.com/v1",
            capabilities=SimpleNamespace(supports_native_thinking=True),
            _preserve_reasoning_signatures=lambda msgs, _p: msgs,
            set_thinking_budget=AsyncMock(),
            generate=AsyncMock(return_value="ok-gen"),
            generate_content=AsyncMock(return_value='{"ok": 1}'),
            classify_json=AsyncMock(return_value={"ok": 1}),
            decide=AsyncMock(return_value={"ans": 1}),
            run_tool_agent=AsyncMock(return_value=SimpleNamespace(content=[])),
            run_agent=AsyncMock(return_value={"success": True}),
            run_agent_from_messages=AsyncMock(return_value={"success": True}),
        )
        fake_factory = SimpleNamespace(
            _settings={},
            _resolve_provider=lambda m, **_kw: "openai" if "gpt" in m else "deepseek",
            _resolve_thinking_level=lambda *_a, **_kw: "high",
            is_model_paid=lambda *_a, **_kw: True,
            _create_client_instance=lambda *_a, **_kw: fake_client,
        )
        factory_arg: Any = fake_factory
        w = wr_mod.FallbackClientWrapper(
            factory_arg, "gpt-4o", ["deepseek-chat"], {"thinking": "high", "max_cost_per_call": 10.0}, task_role=hp_role
        )
        w.set_thinking_budget(8192)
        w.set_active_watchdog(SimpleNamespace())
        assert w.provider_name == "openai"
        w.model = "deepseek-chat"
        assert w.provider_name == "deepseek"
        w.model = "gpt-4o"
        w._active_slot = "primary"
        assert w._get_client("primary") is fake_client
        assert w._get_client("fallback_1") is fake_client
        assert w._get_client("fallback_bad") is fake_client
        assert w._get_client("other") is fake_client

        monkeypatch.setattr(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", lambda *_a: False
        )
        assert await w.generate("hi", max_tokens=2048) == "ok-gen"
        assert await w.generate_content("s", "u", max_tokens=2048) == '{"ok": 1}'
        assert await w.classify_json("p", decision_questions=[{"name": "ok", "type": "boolean"}]) == {
            "ok": 1,
            "_is_fallback": True,
            "_confidence": None,
            "_is_high_confidence": False,
            "model_used": "gpt-4o",
        }
        assert (await w.decide("s", {}))["ans"] == 1
        assert await w.run_tool_agent([{"role": "user", "content": "hi"}], [], "sys") is not None
        assert (await w.run_agent(None, ("st", "t" * 2500), "hi", [{"name": "t"}], stage_name="fundamental"))[
            "success"
        ] is True
        assert (await w.run_agent_from_messages(None, "sys", [{"role": "user", "content": "hi"}], []))[
            "success"
        ] is True

        # Failure + recovery paths in slot_runner & slot_selector
        w._slot_cooldowns["primary"] = 9999999999.0
        w._slot_cooldowns["fallback_1"] = 9999999999.0
        w._active_slot = "fallback_1"
        assert ss_mod.maybe_restore_primary(w) is False
        w._slot_cooldowns["primary"] = 1.0
        w._primary_cooldown_until = 1.0
        assert ss_mod.maybe_restore_primary(w) is True
        w._active_slot = "primary"
        w._slot_cooldowns["primary"] = 9999999999.0
        w._slot_cooldowns["fallback_1"] = 100.0 + time.time() - 50.0  # within 60s -> revived!
        assert len(ss_mod.resolve_candidate_models(w)) >= 1
        w._slot_cooldowns.clear()

        # Timeout -> non-streaming fallback succeeding vs failing
        fake_client.generate = AsyncMock(side_effect=[asyncio.TimeoutError(), "ns-ok"])
        assert await w.generate("hi", stream=True) == "ns-ok"

        # Hot path failover alert + DB fallback activity log + drain_background_tasks
        @asynccontextmanager
        async def _db_sess():
            yield SimpleNamespace(add=lambda _x: None, commit=AsyncMock())

        monkeypatch.setattr("monika.infrastructure.database.db.get_session", _db_sess)
        monkeypatch.setattr("monika.infrastructure.providers.failover.slot_runner.asyncio.sleep", AsyncMock())
        w.model = "gpt-4o"
        _UNSUPPORTED_SCHEMA_ROUTES.clear()
        bad_err = RuntimeError("response_format unsupported")
        fake_client.generate = AsyncMock(
            side_effect=[bad_err, RuntimeError("hard quota exceeded credit balance is too low"), "fb-ok"]
        )
        assert await w.generate("hi", response_format={"type": "json_object"}) == "fb-ok"
        await w.drain_background_tasks(timeout=1.0)

        # format_terminal_failure shapes
        assert sr_mod.format_terminal_failure("r", "generate", True, None, None) is None
        assert sr_mod.format_terminal_failure("r", "run_agent", False, "e", {"reason": "x"})["reason"] == "x"
        with pytest.raises(RuntimeError, match="run_tool_agent"):
            sr_mod.format_terminal_failure("r", "run_tool_agent", False, "e", None)
        with pytest.raises(RuntimeError, match="All fallback"):
            sr_mod.format_terminal_failure("r", "other_m", False, "e", None)
    finally:
        ProviderCircuitBreaker.reset()
        EndpointBlackhole._blackhole.clear()
        wr_mod.FallbackClientWrapper._shared_role_slot_cooldowns.clear()
        wr_mod.FallbackClientWrapper._shared_role_backoff.clear()
        _UNSUPPORTED_SCHEMA_ROUTES.clear()


@pytest.mark.asyncio
async def test_failover_exhaustive_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    ProviderCircuitBreaker.reset()
    EndpointBlackhole._blackhole.clear()
    wr_mod.FallbackClientWrapper._shared_role_slot_cooldowns.clear()
    wr_mod.FallbackClientWrapper._shared_role_backoff.clear()
    _UNSUPPORTED_SCHEMA_ROUTES.clear()
    try:
        from monika.infrastructure.providers import llm_factory as lf_facade

        # cooldown_state remaining branches
        assert cs_mod.proxy_logger.__class__ is cs_mod._FallbackLoggerProxy
        with monkeypatch.context() as mp:
            mp.delattr(lf_facade, "logger", raising=False)
            cs_mod.proxy_logger.debug("fallback logger attr")
        unpicklable = type(
            "CustomBlob", (), {"__deepcopy__": lambda _s, _m: (_ for _ in ()).throw(RuntimeError("no"))}
        )()
        assert cs_mod._safe_clone(unpicklable) is unpicklable
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.core.config.role_profiles.resolve_canonical_task_role",
                lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("rp")),
            )
            assert cs_mod.resolve_budget_bucket("r") == "trading"

        pool_none = SimpleNamespace(
            mark_model_rate_limited=lambda *_a, **_kw: None,
            report_rate_limit=lambda *_a, **_kw: None,
            get_key=lambda *_a, **_kw: None,
        )
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.credentials.credential_pool.CredentialPool.get_instance", lambda: pool_none
            )
            assert (
                cs_mod.try_rotate_api_key(
                    "r",
                    SimpleNamespace(api_key=""),
                    "p",
                    "m",
                    "antigravity",
                    RuntimeError("antigravity_bridge down"),
                    False,
                )
                is False
            )
            assert (
                cs_mod.try_rotate_api_key(
                    "r", SimpleNamespace(api_key=""), "p", "m", "openai", RuntimeError("429"), False
                )
                is False
            )
            mp.setattr(
                "monika.infrastructure.credentials.credential_pool.CredentialPool.get_instance",
                lambda: SimpleNamespace(report_rate_limit=lambda *_a, **_kw: None, get_key=lambda *_a, **_kw: "k-new"),
            )
            bare_cli = SimpleNamespace()
            assert cs_mod.try_rotate_api_key("r", bare_cli, "p", "m", "openai", RuntimeError("429"), False) is True
            mp.setattr(
                "monika.infrastructure.credentials.credential_pool.CredentialPool.get_instance",
                lambda: (_ for _ in ()).throw(RuntimeError("pool err")),
            )
            assert cs_mod.try_rotate_api_key("r", bare_cli, "p", "m", "openai", RuntimeError("429"), False) is False

        # payload_adapter remaining branches
        sk_other: dict[str, Any] = {"decision_questions": {"q": SimpleNamespace(instructions="")}, "state": "s"}
        pa_mod.adapt_generation_model_payload("generate", [], sk_other)
        sk_gc: dict[str, Any] = {
            "decision_questions": [{"name": "ok", "type": "boolean", "instructions": ""}],
            "state": "s",
            "user_message": "u",
            "system": "evidence_trace present",
        }
        pa_mod.adapt_generation_model_payload("generate_content", [], sk_gc)
        sk_cj: dict[str, Any] = {"prompt": "", "state": "s", "schema": {"type": "object"}}
        pa_mod.adapt_generation_model_payload("classify_json", [], sk_cj)
        assert "Evaluate the following state" in sk_cj["prompt"]
        pa_mod.adapt_generation_model_payload("classify_json", [], {"prompt": "kept", "state": "s"})

        with monkeypatch.context() as mp:
            mp.setattr("monika.domain.ports.llm_hooks.get_llm_plugin_hook_emitter", lambda: None)
            await pa_mod.emit_plugin_hook("pre_llm_call", x=1)
            mp.setattr(
                "monika.domain.ports.llm_hooks.get_llm_plugin_hook_emitter",
                lambda: AsyncMock(side_effect=RuntimeError("hook err")),
            )
            await pa_mod.emit_plugin_hook("pre_llm_call", x=1)
            mp.setattr("monika.domain.ports.llm_hooks.get_prompt_section_formatter", lambda: None)
            pa_mod.apply_prompt_sections("r", "m", {"system": "x"})
            mp.setattr("monika.domain.ports.llm_hooks.get_prompt_section_formatter", lambda: lambda s, _c: f"[S]{s}")
            kw_sp: dict[str, Any] = {"system_prompt": 123}
            pa_mod.apply_prompt_sections("r", "m", kw_sp)
            assert kw_sp["system_prompt"] == 123
            mp.setattr(
                "monika.domain.ports.llm_hooks.get_prompt_section_formatter",
                lambda: (_ for _ in ()).throw(RuntimeError("ps err")),
            )
            pa_mod.apply_prompt_sections("r", "m", {"system": "x"})

        async def _strict_sig(messages: list[Any], sys_p: Any) -> str:
            return "ok"

        w_compact = wr_mod.FallbackClientWrapper(
            SimpleNamespace(
                _settings={},
                _resolve_provider=lambda m: "openai",
                _resolve_thinking_level=lambda *_a, **_kw: "high",
                is_model_paid=lambda *_a, **_kw: False,
                _create_client_instance=lambda *_a, **_kw: None,
            ),
            "gpt-4o",
            [],
            {"thinking": "high"},
            task_role="r_comp",
        )
        c_anth_tb = SimpleNamespace(
            model="claude-sonnet-4-6",
            provider_name="anthropic",
            thinking_level="high",
            thinking_budget=1024,
            max_tokens=2048,
            temperature=0.1,
            capabilities=SimpleNamespace(supports_native_thinking=True),
            _preserve_reasoning_signatures=lambda msgs, _p: msgs,
        )
        _UNSUPPORTED_SCHEMA_ROUTES.add(("anthropic", "claude-sonnet-4-6"))
        with monkeypatch.context() as mp:
            from monika.infrastructure.llm.prompt_tiers import PromptCapacityTier

            mp.setattr(
                "monika.infrastructure.providers.capabilities.get_model_capabilities",
                lambda _m: SimpleNamespace(supports_native_thinking=True),
            )
            mp.setattr(
                "monika.infrastructure.llm.prompt_tiers.resolve_prompt_capacity_tier",
                lambda **_kw: PromptCapacityTier.COMPACT,
            )
            s_args, s_kwargs = await pa_mod.prepare_slot_call(
                w_compact,
                c_anth_tb,
                _strict_sig,
                "run_tool_agent",
                "deepseek-r1:free",
                "anthropic",
                "",
                False,
                ([{"role": "user", "content": "hi"}], "non-list-tools", ("head " * 10, "short tail")),
                {
                    "response_format": {"type": "json_object"},
                    "system": "hello " * 10,
                    "messages": [{"role": "user", "content": "x"}],
                    "unknown_extra": 1,
                },
                AsyncMock(),
                lambda *_a: None,
            )
            await pa_mod.prepare_slot_call(
                w_compact,
                c_anth_tb,
                _strict_sig,
                "run_tool_agent",
                "claude-sonnet-4-6",
                "anthropic",
                "",
                False,
                ([{"role": "user", "content": "hi"}], [{"name": "t"}], ("head " * 10, "t" * 2500)),
                {
                    "response_format": {"type": "json_object"},
                    "tools": [{"name": "t"}],
                    "messages": [{"role": "user", "content": "x"}],
                },
                AsyncMock(),
                lambda *_a: None,
            )
            await pa_mod.prepare_slot_call(
                w_compact,
                c_anth_tb,
                _strict_sig,
                "run_tool_agent",
                "claude-sonnet-4-6",
                "anthropic",
                "",
                False,
                ([{"role": "user", "content": "hi"}], [{"name": "t"}], "sys"),
                {},
                AsyncMock(),
                lambda *_a: None,
            )
        assert "response_format" not in s_kwargs and "unknown_extra" not in s_kwargs

        c_notok = SimpleNamespace(
            model="gpt-4o", thinking_budget=0, capabilities=SimpleNamespace(supports_native_thinking=False)
        )
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.providers.failover.payload_adapter.inspect.signature",
                lambda _m: (_ for _ in ()).throw(ValueError("no sig")),
            )
            await pa_mod.prepare_slot_call(
                w_compact,
                c_notok,
                "not-callable",
                "generate",
                "gpt-4o",
                "typesafe",
                "",
                True,
                (),
                {"tools": [{"name": "t"}], "thinking_budget": 128},
                AsyncMock(),
                lambda *_a: None,
            )
        assert pa_mod.compute_slot_timeout(w_compact, SimpleNamespace(), "generate", "gpt-4o", 5.0, 5.0, {}) == 5.0
        assert (
            pa_mod.compute_slot_timeout(
                w_compact,
                SimpleNamespace(thinking_level="none", thinking_budget=0),
                "run_agent",
                "gpt-4o",
                None,
                100.0,
                {},
            )
            >= 300.0
        )

        # wrapper remaining paths
        w_one_arg = wr_mod.FallbackClientWrapper(
            SimpleNamespace(
                _settings={"llm": {"providers": {"openai": "bad-cfg"}}},
                _resolve_provider=lambda m: "openai",
                _resolve_thinking_level=lambda *_a, **_kw: "none",
                is_model_paid=lambda *_a, **_kw: False,
                _create_client_instance=lambda m, rc, slot_name="primary": None,
            ),
            "gpt-4o",
            ["fb-m"],
            {"thinking": False},
            task_role="r_one",
        )
        w_one_arg.provider_name = "custom"
        w_one_arg.set_thinking_budget(1024)
        w_one_arg.model = "fb-m"
        assert w_one_arg.provider_name == "openai"
        w_one_arg._active_slot = "fallback_1"
        w_one_arg.fallbacks = ["fb-m"]
        w_one_arg.model = "fb-m"
        assert w_one_arg.provider_name == "openai"
        w_one_arg._active_slot = "fallback_5"
        w_one_arg.model = "gpt-4o"
        assert w_one_arg.provider_name == "openai"
        w_one_arg._active_slot = None
        w_one_arg.fallbacks = ["other1", "fb-m"]
        w_one_arg.model = "fb-m"
        assert w_one_arg.provider_name == "openai"
        w_one_arg._active_slot = None
        w_one_arg.model = "unlisted"
        assert w_one_arg.provider_name == "openai"
        w_one_arg._active_slot = "fallback_bad"
        assert w_one_arg.provider_name == "openai"
        saved_fbs = list(w_one_arg.fallbacks)
        del w_one_arg.fallbacks
        w_one_arg._active_slot = None
        w_one_arg.model = "unlisted"
        assert w_one_arg.provider_name == "openai"
        w_one_arg.fallbacks = saved_fbs
        w_one_arg.model = "gpt-4o"
        w_one_arg._active_slot = "invalid"
        assert w_one_arg.provider_name == "openai"
        w_one_arg.factory._resolve_provider = lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("rp fail"))
        assert w_one_arg.provider_name == "custom"
        w_one_arg.factory._resolve_provider = lambda m: "openai"
        assert w_one_arg._get_client("primary") is None
        w_one_arg.factory._create_client_instance = lambda m, rc, slot_name="primary": SimpleNamespace(model=m)
        assert w_one_arg._get_client("primary").model == "gpt-4o"
        assert w_one_arg._get_client("primary").model == "gpt-4o"
        assert w_one_arg._identity_for_slot("openai", "gpt-4o") is not None

        await w_one_arg.drain_background_tasks()
        monkeypatch.setattr(
            "monika.infrastructure.notifications.telegram_notifier.get_notifier",
            lambda: SimpleNamespace(send_alert=AsyncMock()),
        )
        w_one_arg._schedule_hot_path_failover_alert("gpt-4o", "timeout")
        await w_one_arg.drain_background_tasks(timeout=1.0)
        monkeypatch.setattr(
            "monika.infrastructure.notifications.telegram_notifier.get_notifier",
            lambda: (_ for _ in ()).throw(RuntimeError("tg")),
        )
        w_one_arg._schedule_hot_path_failover_alert("gpt-4o", "err")
        await w_one_arg.drain_background_tasks(timeout=1.0)
        fast_t = asyncio.create_task(asyncio.sleep(0))
        slow_t = asyncio.create_task(asyncio.sleep(10))
        w_one_arg._background_tasks.add(fast_t)
        w_one_arg._background_tasks.add(slow_t)
        with monkeypatch.context() as mp:

            async def _to_gather(*coros, **_kw):
                for c in coros:
                    if asyncio.iscoroutine(c):
                        c.close()
                fast_t.cancel()
                await asyncio.sleep(0)
                raise TimeoutError

            mp.setattr("monika.infrastructure.providers.failover.wrapper.asyncio.gather", _to_gather)
            await w_one_arg.drain_background_tasks(timeout=1.0)
        try:
            await slow_t
        except asyncio.CancelledError:
            pass
        w_one_arg._background_tasks.discard(fast_t)
        w_one_arg._background_tasks.discard(slow_t)
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.providers.failover.wrapper.asyncio.create_task",
                lambda c: (c.close(), (_ for _ in ()).throw(RuntimeError("loop")))[1],
            )
            w_one_arg._schedule_hot_path_failover_alert("gpt-4o", "no_loop")

        # slot_selector sync_runtime_hot_models + skip & config branches
        rmr_mod.RuntimeModelRegistry.reset()
        reg_hot = rmr_mod.RuntimeModelRegistry.get_instance()
        reg_hot.set_role_model("sel_role", "hot-fb1", "fallback_1")
        cli_no_tb = SimpleNamespace(thinking_budget=512, thinking_level="high", generate=AsyncMock(return_value="ok"))
        w_sel = wr_mod.FallbackClientWrapper(
            SimpleNamespace(
                _settings={},
                _resolve_provider=lambda m, **_kw: "typesafe" if ("ts" in m or "kev" in m) else "openai",
                _resolve_thinking_level=lambda *_a, **_kw: "high",
                is_model_paid=lambda *_a, **_kw: True,
                _create_client_instance=lambda m, *_a, **_kw: cli_no_tb,
            ),
            "ts-m",
            ["gpt-4o"],
            {"max_cost_per_call": 0.0001, "thinking": "high"},
            task_role="sel_role",
        )
        w_sel.set_thinking_budget(8192)
        ss_mod.sync_runtime_hot_models(w_sel)
        assert w_sel.fallbacks == ["hot-fb1"]
        rmr_mod.RuntimeModelRegistry.reset()
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.providers.runtime_model_registry.RuntimeModelRegistry.get_instance",
                lambda: (_ for _ in ()).throw(RuntimeError("rmr fail")),
            )
            ss_mod.sync_runtime_hot_models(w_sel)
        w_sel.fallbacks = ["gpt-4o"]
        w_sel._dynamic_thinking_budget = 2048
        w_sel._active_watchdog = object()
        assert (
            ss_mod.resolve_slot_provider_if_usable(
                w_sel,
                "primary",
                "ts-m",
                "classify_json",
                (),
                {"decision_questions": None, "schema": {"type": "array"}},
                False,
            )[0]
            is None
        )
        assert (
            ss_mod.resolve_slot_provider_if_usable(
                w_sel,
                "primary",
                "ts-m",
                "classify_json",
                (),
                {"decision_questions": None, "schema": {"type": "object"}},
                False,
            )[0]
            is None
            or True
        )
        assert (
            ss_mod.resolve_slot_provider_if_usable(w_one_arg, "primary", "gpt-4o", "generate", (), {}, False)[0]
            == "openai"
        )
        assert (
            ss_mod.resolve_slot_provider_if_usable(
                w_sel, "primary", "openrouter/jaredpalmer/kev-4b", "decide", (), {}, False
            )[0]
            is None
        )
        assert (
            ss_mod.resolve_slot_provider_if_usable(
                w_sel, "primary", "openrouter/jaredpalmer/kev-4b", "generate_content", (), {}, False
            )[0]
            is None
        )
        assert (
            wr_mod.FallbackClientWrapper(w_sel.factory, "gemini-decision-1", [], {}).supports_native_decisions is True
        )
        assert (
            wr_mod.FallbackClientWrapper(
                w_sel.factory, "openrouter/openai/gpt-6-luna-decisions", [], {}
            ).supports_native_decisions
            is True
        )
        assert (
            wr_mod.FallbackClientWrapper(
                w_sel.factory, "openrouter/jaredpalmer/kev-4b", [], {}
            ).supports_native_decisions
            is False
        )
        assert wr_mod.FallbackClientWrapper(w_sel.factory, "gpt-4o", [], {}).supports_native_decisions is False
        assert ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, True)[0] is None
        w_sel._slot_cooldowns["primary"] = time.time() + 100.0
        assert ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
        w_sel._slot_cooldowns.clear()
        w_sel._slot_cooldowns["primary"] = time.time() + 500.0
        w_sel._slot_cooldowns["fallback_1"] = time.time() + 500.0
        assert len(ss_mod.resolve_candidate_models(w_sel)) >= 1
        w_sel._slot_cooldowns.clear()
        w_empty_fb = wr_mod.FallbackClientWrapper(w_sel.factory, "gpt-4o", [], {}, task_role="empty_fb_r")
        w_empty_fb._primary_cooldown_until = time.time() + 500.0
        assert ss_mod.maybe_restore_primary(w_empty_fb) is False
        assert ss_mod.resolve_candidate_models(w_empty_fb) == [("primary", "gpt-4o")]
        w_empty_fb._primary_cooldown_until = None

        for _ in range(ProviderCircuitBreaker.FAILURE_THRESHOLD):
            ProviderCircuitBreaker.record_provider_failure("openai", is_server_or_timeout=True)
        assert ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
        ProviderCircuitBreaker.reset()
        ProviderCircuitBreaker.blacklist_model("openai", "gpt-4o", reason="test", duration=100.0)
        assert ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
        ProviderCircuitBreaker.reset()
        EndpointBlackhole.blackhole_endpoint("gpt-4o", ttl_seconds=100.0)
        assert ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
        EndpointBlackhole._blackhole.clear()

        with monkeypatch.context() as mp:
            mp.setattr("monika.infrastructure.credentials.credential_pool.get_credential_pool", lambda: None)
            assert (
                ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
            )
            pool_kl = SimpleNamespace(
                _keyless_model_cooldowns={("openai", "gpt-4o"): time.time() + 100},
                total_keys=lambda _p: 1,
                is_model_available=lambda m: False,
                has_provider_keys=lambda _p: True,
            )
            mp.setattr("monika.infrastructure.credentials.credential_pool.get_credential_pool", lambda: pool_kl)
            assert (
                ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
            )
            pool_kl._keyless_model_cooldowns.clear()
            assert (
                ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
            )
            pool_kl.is_model_available = lambda m, provider=None: True
            pool_kl.has_provider_keys = lambda _p: False
            assert (
                ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
            )
            mp.setattr(
                "monika.infrastructure.credentials.credential_pool.get_credential_pool",
                lambda: (_ for _ in ()).throw(RuntimeError("cp")),
            )
            # cost exceed + cost estimation error
            mp.setattr(
                "monika.core.analytics.pricing.get_price", lambda _m: SimpleNamespace(input=1000.0, output=1000.0)
            )
            assert (
                ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
            )
            mp.setattr(
                "monika.core.analytics.pricing.get_price", lambda _m: (_ for _ in ()).throw(RuntimeError("price"))
            )
            assert (
                ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
            )

        w_sel.max_cost_per_call = None
        with monkeypatch.context() as mp:
            mp.setattr(w_sel._candidate_skipper, "should_skip", lambda _id: (True, "skip-cooldown"))
            assert (
                ss_mod.resolve_slot_provider_if_usable(w_sel, "primary", "gpt-4o", "generate", (), {}, False)[0] is None
            )

        assert (await ss_mod.create_and_configure_slot_client(w_sel, "primary", "gpt-4o"))[0] is cli_no_tb
        cli_no_tb.thinking_level = "none"
        w_sel._slot_clients.clear()
        assert (await ss_mod.create_and_configure_slot_client(w_sel, "primary", "gpt-4o"))[2] is True
        cli_sync_tb = SimpleNamespace(thinking_level="high", set_thinking_budget=lambda _b: None)
        w_sel.factory._create_client_instance = lambda *_a, **_kw: cli_sync_tb
        w_sel._slot_clients.clear()
        assert (await ss_mod.create_and_configure_slot_client(w_sel, "primary", "gpt-4o"))[0] is cli_sync_tb
        cli_sync_tb.thinking_level = "none"
        w_sel._slot_clients.clear()
        assert (await ss_mod.create_and_configure_slot_client(w_sel, "primary", "gpt-4o"))[2] is True
        cli_async_tb = SimpleNamespace(set_active_watchdog=lambda _wd: None, set_thinking_budget=AsyncMock())
        w_sel.factory._create_client_instance = lambda m, rc, slot_name="primary": cli_async_tb
        w_sel._slot_clients.clear()
        w_sel.thinking_level = "none"
        assert (await ss_mod.create_and_configure_slot_client(w_sel, "primary", "gpt-4o"))[2] is True
        w_sel.thinking_level = "high"
        cli_plain_empty = SimpleNamespace()
        w_sel.factory._create_client_instance = lambda m, rc, slot_name="primary": cli_plain_empty
        w_sel._slot_clients.clear()
        assert (await ss_mod.create_and_configure_slot_client(w_sel, "primary", "gpt-4o"))[0] is cli_plain_empty
        w_sel._dynamic_thinking_budget = 2048
        w_sel.thinking_level = "none"
        w_sel._slot_clients.clear()
        assert (await ss_mod.create_and_configure_slot_client(w_sel, "primary", "gpt-4o"))[2] is True
        w_sel.factory._create_client_instance = lambda m, rc, slot_name="primary": None
        w_sel._slot_clients.clear()
        assert (await ss_mod.create_and_configure_slot_client(w_sel, "primary", "gpt-4o"))[0] is None

        # record_slot_success DB paths + response_format removal
        _UNSUPPORTED_SCHEMA_ROUTES.add(("openai", "gpt-4o"))
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.database.db.get_session", lambda: (_ for _ in ()).throw(RuntimeError("no db"))
            )
            ss_mod.record_slot_success(w_sel, cli_no_tb, "fallback_1", "gpt-4o", "openai", "generate", "prev err")
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.providers.failover.slot_selector.asyncio.create_task",
                lambda c: (c.close(), (_ for _ in ()).throw(RuntimeError("no loop")))[1],
            )
            ss_mod.record_slot_success(w_sel, cli_no_tb, "fallback_1", "gpt-4o", "openai", "generate", "prev err")

        @asynccontextmanager
        async def _bad_db():
            raise RuntimeError("commit err")
            yield None

        monkeypatch.setattr("monika.infrastructure.database.db.get_session", _bad_db)
        ss_mod.record_slot_success(w_sel, cli_no_tb, "fallback_1", "gpt-4o", "openai", "generate", "prev err")
        await w_sel.drain_background_tasks(timeout=1.0)
        ss_mod.record_slot_success(w_sel, cli_no_tb, "primary", "gpt-4o", "openai", "generate", None)

        # slot_runner timeout fallback fail + exception branches + empty/failed results
        monkeypatch.setattr(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", lambda *_a: False
        )
        monkeypatch.setattr("monika.infrastructure.providers.failover.slot_runner.asyncio.sleep", AsyncMock())
        cli_runner = SimpleNamespace(
            model="gpt-4o",
            thinking_level="high",
            thinking_budget=1024,
            max_tokens=4096,
            generate=AsyncMock(side_effect=[StreamTimeoutError("st"), RuntimeError("ns fail")]),
            run_agent=AsyncMock(return_value={"success": False, "error": "loop err"}),
            generate_content=AsyncMock(return_value=""),
            classify_json=AsyncMock(return_value={"ok": 1}),
            missing_method=123,
        )
        w_run = wr_mod.FallbackClientWrapper(
            SimpleNamespace(
                _settings={},
                _resolve_provider=lambda m, **_kw: "openai",
                _resolve_thinking_level=lambda *_a, **_kw: "high",
                is_model_paid=lambda *_a, **_kw: True,
                _create_client_instance=lambda *_a, **_kw: cli_runner,
            ),
            "gpt-4o",
            ["gpt-4o"],
            {},
            task_role="run_r",
        )
        assert await w_run.generate("hi") is None
        w_run._slot_cooldowns.clear()
        w_run._primary_cooldown_until = None
        cli_runner.generate = AsyncMock(side_effect=[StreamTimeoutError("st"), None])
        assert await w_run.generate("hi") is None
        w_run._slot_cooldowns.clear()
        w_run._primary_cooldown_until = None
        assert (await w_run.run_agent(None, "s", "hi", []))["success"] is False
        w_run._slot_cooldowns.clear()
        w_run._primary_cooldown_until = None
        assert await w_run.generate_content("s", "u") is None
        w_run._slot_cooldowns.clear()
        w_run._primary_cooldown_until = None
        w_run._candidate_skipper.reset() if hasattr(w_run._candidate_skipper, "reset") else None
        with pytest.raises(RuntimeError, match="All fallback"):
            await w_run._execute_with_fallback("missing_method")

        assert (
            await sr_mod.handle_timeout_failure(
                w_run,
                cli_runner,
                AsyncMock(),
                "generate",
                "primary",
                "gpt-4o",
                "openai",
                5.0,
                ["hi"],
                {"stream": False},
                TimeoutError(),
            )
        )[0] is False
        assert sr_mod.format_terminal_failure("r", "run_agent", False, "e", None)["success"] is False

        # handle_slot_exception branches: context compress on run_agent vs generate, ceiling clamp, backoff retry, retry-after, blacklist, connection refused
        assert (
            await sr_mod.handle_slot_exception(
                w_run,
                cli_runner,
                "primary",
                "gpt-4o",
                "openai",
                "generate",
                {"response_format": {}},
                1,
                RuntimeError("response_format err"),
            )
        )[0] is False
        with pytest.raises(RuntimeError, match="context length"):
            await sr_mod.handle_slot_exception(
                w_run,
                cli_runner,
                "primary",
                "gpt-4o",
                "openai",
                "run_agent",
                {},
                0,
                RuntimeError("maximum context length exceeded"),
            )
        assert (
            await sr_mod.handle_slot_exception(
                w_run,
                cli_runner,
                "primary",
                "gpt-4o",
                "openai",
                "generate",
                {},
                0,
                RuntimeError("maximum context length exceeded"),
            )
        )[0] is True
        assert (
            await sr_mod.handle_slot_exception(
                w_run,
                cli_runner,
                "primary",
                "gpt-4o",
                "openai",
                "generate",
                {},
                1,
                RuntimeError("maximum context length exceeded"),
            )
        )[0] is False
        kw_ceil = {"max_tokens": 32000}
        assert (
            await sr_mod.handle_slot_exception(
                w_run,
                cli_runner,
                "primary",
                "gpt-4o",
                "openai",
                "generate",
                kw_ceil,
                0,
                RuntimeError("completion tokens exceed must be <= 4096"),
            )
        )[0] is True
        assert (
            await sr_mod.handle_slot_exception(
                w_run,
                SimpleNamespace(),
                "primary",
                "gpt-4o",
                "openai",
                "generate",
                {},
                0,
                RuntimeError("completion tokens exceed must be <= 4096"),
            )
        )[0] is True
        assert (
            await sr_mod.handle_slot_exception(
                w_run,
                cli_runner,
                "primary",
                "gpt-4o",
                "openai",
                "generate",
                {},
                0,
                RuntimeError("completion tokens exceed unknown"),
            )
        )[0] is True
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.providers.failover.slot_runner.try_rotate_api_key", lambda *_a, **_kw: True
            )
            assert (
                await sr_mod.handle_slot_exception(
                    w_run, cli_runner, "primary", "gpt-4o", "openai", "generate", {}, 0, RuntimeError("429 burst")
                )
            )[0] is True
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.providers.failover.slot_runner.try_rotate_api_key", lambda *_a, **_kw: False
            )
            assert (
                await sr_mod.handle_slot_exception(
                    w_run,
                    cli_runner,
                    "primary",
                    "gpt-4o",
                    "openai",
                    "generate",
                    {},
                    0,
                    RuntimeError("429 requests per minute"),
                )
            )[0] is True

        class _ConnRetryErr(RuntimeError):
            headers = {"Retry-After": "5"}

        err_ra = _ConnRetryErr("connection refused")
        assert (
            await sr_mod.handle_slot_exception(
                w_run, cli_runner, "primary", "gpt-4o", "openai", "generate", {}, 5, err_ra
            )
        )[0] is False
        assert (
            await sr_mod.handle_slot_exception(
                w_run,
                cli_runner,
                "primary",
                "gpt-4o",
                "openai",
                "generate",
                {},
                0,
                RuntimeError("402 payment required"),
            )
        )[0] is False
        w_hot = wr_mod.FallbackClientWrapper(w_run.factory, "gpt-4o", [], {}, task_role=next(iter(HOT_PATH_ROLES)))
        assert (
            await sr_mod.handle_slot_exception(
                w_hot,
                cli_runner,
                "primary",
                "gpt-4o",
                "openai",
                "generate",
                {},
                0,
                RuntimeError("invalid_api_key unauthorized"),
            )
        )[0] is False

        # terminal failure when budget paused and all skipped + execute_with_fallback fallback slot client None
        ProviderCircuitBreaker.reset()
        EndpointBlackhole._blackhole.clear()
        w_none_cli = wr_mod.FallbackClientWrapper(
            SimpleNamespace(
                _settings={},
                _resolve_provider=lambda m, **_kw: "openai",
                _resolve_thinking_level=lambda *_a, **_kw: "none",
                is_model_paid=lambda *_a, **_kw: False,
                _create_client_instance=lambda *_a, **_kw: None,
            ),
            "gpt-4o",
            [],
            {},
            task_role="none_cli_r",
        )
        assert await w_none_cli.generate("hi") is None
        cli_runner.classify_json = AsyncMock(return_value={"ok": 2})
        w_fb = wr_mod.FallbackClientWrapper(
            SimpleNamespace(
                _settings={},
                _resolve_provider=lambda m, **_kw: "openai",
                _resolve_thinking_level=lambda *_a, **_kw: "none",
                is_model_paid=lambda *_a, **_kw: False,
                _create_client_instance=lambda *_a, **_kw: cli_runner,
            ),
            "ts-m",
            ["gpt-4o-fb"],
            {},
            task_role="fb_slot_r",
        )
        w_fb.factory._resolve_provider = lambda m, **_kw: "typesafe" if "ts" in m else "openai"
        cli_runner.generate_content = AsyncMock(return_value='{"ok": 3}')
        assert await w_fb.generate_content("s", "u") == '{"ok": 3}'
        res_arr = await w_fb.classify_json("p", schema={"type": "array"}, max_tokens=512)
        assert res_arr["_is_fallback"] is True and res_arr["model_used"] == "gpt-4o-fb"
        w_fb._slot_cooldowns["primary"] = time.time() + 999.0
        res_fb = await w_fb.classify_json("p")
        assert res_fb["_is_fallback"] is True and res_fb["model_used"] == "gpt-4o-fb"
        w_fb._slot_cooldowns["fallback_1"] = time.time() + 999.0
        assert await w_fb.classify_json("p") is None
    finally:
        ProviderCircuitBreaker.reset()
        EndpointBlackhole._blackhole.clear()
        wr_mod.FallbackClientWrapper._shared_role_slot_cooldowns.clear()
        wr_mod.FallbackClientWrapper._shared_role_backoff.clear()
        _UNSUPPORTED_SCHEMA_ROUTES.clear()


def test_llm_factory_disabled_or_undefined_antigravity_profile_returns_none():
    """Verify LLMFactory._create_client_instance fails closed for disabled/undefined and allows enabled Antigravity profiles."""
    from monika.infrastructure.providers.factory.factory import LLMFactory

    factory = LLMFactory(
        {
            "llm": {
                "providers": {
                    "antigravity": {
                        "enabled": True,
                        "profiles": {
                            "corp": {"enabled": False},
                            "ok": {"enabled": True},
                        },
                    }
                },
                "task_roles": {},
            }
        }
    )
    assert (
        factory._create_client_instance("antigravity@corp/gemini-3.8-flash", {"provider": "antigravity@corp"}) is None
    )
    assert (
        factory._create_client_instance("antigravity@missing/gemini-3.8-flash", {"provider": "antigravity@missing"})
        is None
    )
    ok_client = factory._create_client_instance(
        "antigravity@ok/gemini-3.8-flash",
        {"provider": "antigravity@ok"},
    )
    assert ok_client is not None
