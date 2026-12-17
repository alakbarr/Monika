# ==============================================================================
# File: tests/provider/test_multitier_subscription_routing.py
# ==============================================================================

"""
Unit tests for Monika Multi-Tier Subscription & Provider Routing.
Validates:
1. Provider prefix resolution for antigravity and opencode.
2. Model catalog alias mapping (remote_model / model_name translation).
3. ProviderRegistry _create_antigravity behavior with direct OAuth token vs proxy.
4. GeminiProvider OAuth Bearer token handling and Argon/Pro quota attribution.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import get_quota_for_model
from monika.infrastructure.providers.gemini_provider import GeminiProvider
from monika.infrastructure.providers.llm_factory import LLMFactory
from monika.infrastructure.providers.openai_provider import OpenAIProvider
from monika.infrastructure.providers.opencode_provider import OpenCodeProvider
from monika.infrastructure.providers.provider_registry import ProviderRegistry


def test_provider_prefix_resolution_opencode_and_antigravity():
    settings = {
        "llm": {
            "model_catalog": {},
            "providers": {
                "opencode": {"enabled": True},
                "antigravity": {"enabled": True},
                "openrouter": {"enabled": True},
            },
        }
    }
    factory = LLMFactory(settings)

    assert factory._resolve_provider("opencode:gemini-4-argon-contributor") == "opencode"
    assert factory._resolve_provider("opencode:deepseek-v4.1-flash") == "opencode"
    assert factory._resolve_provider("opencode_go:glm-5.3-flash") == "opencode_go"
    assert factory._resolve_provider("muse-spark-1.2-contributor") == "opencode"
    assert factory._resolve_provider("muse-spark-1.3-contributor") == "opencode"
    assert factory._resolve_provider("muse-spark-1.2-contributor-openrouter") == "openrouter"
    assert factory._resolve_provider("muse-spark-1.3-contributor-openrouter") == "openrouter"
    assert factory._resolve_provider("meta/muse-spark-1.2-contributor") == "openrouter"
    assert factory._resolve_provider("antigravity:gemini-4-argon") == "antigravity"
    assert factory._resolve_provider("agy:gemini-4-argon") == "agy"
    assert factory._resolve_provider("openrouter:google/gemini-4-argon") == "openrouter"


def test_model_catalog_alias_mapping():
    settings = {
        "llm": {
            "providers": {
                "opencode": {"enabled": True, "api_key": "test_opencode_key"},
                "openrouter": {"enabled": True, "api_key": "test_openrouter_key"},
            },
            "model_catalog": {
                "gemini-4-argon-opencode": {
                    "provider": "opencode",
                    "model_name": "gemini-4-argon-contributor",
                },
                "gemini-4-argon-openrouter": {
                    "provider": "openrouter",
                    "model_name": "google/gemini-4-argon",
                },
                "muse-spark-1.2-opencode": {
                    "provider": "opencode",
                    "model_name": "muse-spark-1.2-contributor",
                },
                "muse-spark-1.2-contributor-openrouter": {
                    "provider": "openrouter",
                    "model_name": "meta/muse-spark-1.2-contributor",
                },
            },
            "task_roles": {},
        }
    }
    factory = LLMFactory(settings)
    role_config = {"max_tokens": 4096, "temperature": 0.0}

    # Test OpenCode alias mapping
    client_oc = factory._create_client_instance("gemini-4-argon-opencode", role_config)
    assert isinstance(client_oc, OpenCodeProvider)
    assert client_oc.model == "gemini-4-argon"
    assert client_oc.raw_model_name == "gemini-4-argon-contributor"
    assert client_oc.provider_name == "opencode"

    # Test OpenRouter alias mapping
    client_or = factory._create_client_instance("gemini-4-argon-openrouter", role_config)
    assert client_or is not None
    assert client_or.model == "google/gemini-4-argon"

    # Test Muse Spark OpenCode alias mapping
    client_muse_oc = factory._create_client_instance("muse-spark-1.2-opencode", role_config)
    assert isinstance(client_muse_oc, OpenCodeProvider)
    assert client_muse_oc.model == "muse-spark-1.2-contributor"
    assert client_muse_oc.provider_name == "opencode"

    # Test Muse Spark OpenRouter Contributor alias mapping
    client_muse_or = factory._create_client_instance("muse-spark-1.2-contributor-openrouter", role_config)
    assert client_muse_or is not None
    assert client_muse_or.model == "meta/muse-spark-1.2-contributor"


def test_provider_registry_antigravity_acp_provider_creation():
    from monika.infrastructure.providers.antigravity_provider import AntigravityProvider
    from monika.infrastructure.providers.circuit_breaker import EndpointBlackhole

    EndpointBlackhole.reset()
    settings = {"llm": {"providers": {"antigravity": {"enabled": True, "max_retries": 0}}}}
    role_config = {"max_tokens": 8192, "temperature": 0.0}

    with (
        patch(
            "monika.infrastructure.auth.antigravity_bridge.get_antigravity_bridge_token",
            return_value="local-boot-token-123",
        ),
        patch("monika.infrastructure.auth.antigravity_bridge.check_antigravity_bridge_health") as mock_health,
        patch("monika.infrastructure.auth.antigravity_bridge_launcher.ensure_antigravity_bridge_running") as mock_spawn,
    ):
        client = ProviderRegistry.create_client(
            provider_name="antigravity",
            model_name="gemini-4-hydrogen-xhigh",
            settings=settings,
            role_config=role_config,
        )
        assert isinstance(client, AntigravityProvider)
        assert isinstance(client, OpenAIProvider)
        assert not isinstance(client, GeminiProvider)
        assert client.model == "gemini-4-hydrogen-xhigh"
        assert client.provider_name == "antigravity"
        assert client.api_key == "local-boot-token-123"
        assert client._prompt_cache_key_supported is False
        assert not mock_health.called
        assert not mock_spawn.called

        # Verify agy alias resolves identically without blocking
        client_agy = ProviderRegistry.create_client(
            provider_name="agy",
            model_name="claude-sonnet-5-5-medium",
            settings=settings,
            role_config=role_config,
        )
        assert isinstance(client_agy, AntigravityProvider)
        assert client_agy.provider_name == "antigravity"

    # Blackholed antigravity endpoint fails closed synchronously (returns None)
    EndpointBlackhole.blackhole_endpoint("antigravity", ttl_seconds=30.0)
    try:
        blocked = ProviderRegistry.create_client(
            provider_name="antigravity",
            model_name="gemini-3.8-flash",
            settings=settings,
            role_config=role_config,
        )
        assert blocked is None
    finally:
        EndpointBlackhole.reset()


def test_antigravity_model_compatibility_and_hydrogen_effort():
    from monika.infrastructure.providers.capabilities import map_effort_for_model

    factory = LLMFactory(settings={})
    for model_id in (
        "gemini-4-hydrogen-xhigh",
        "gemini-4-argon",
        "gemini-3.8-flash",
        "claude-sonnet-5-5-medium",
        "claude-opus-5-5-high",
        "gpt-oss-120b-medium",
        "gemini-pro-orchestrator-g1-pro",
    ):
        assert factory._is_model_compatible_with_provider(model_id, "antigravity") is True
        assert factory._is_model_compatible_with_provider(model_id, "agy") is True

    assert map_effort_for_model("xhigh", model_name="gemini-4-hydrogen", provider_name="antigravity") == "xhigh"
    assert map_effort_for_model("max", model_name="gemini-4-hydrogen-xhigh", provider_name="agy") == "xhigh"
    assert map_effort_for_model("xhigh", model_name="gemini-4-neon", provider_name="antigravity") == "xhigh"
    assert map_effort_for_model("max", model_name="gemini-4-neon", provider_name="agy") == "xhigh"
    assert map_effort_for_model("xhigh", model_name="gemini-4-argon", provider_name="antigravity") == "high"
    assert map_effort_for_model("xhigh", model_name="gemini-4-carbon", provider_name="antigravity") == "high"
    assert map_effort_for_model("xhigh", model_name="gemini-4-neon", provider_name="gemini") == "xhigh"
    assert map_effort_for_model("xhigh", model_name="gemini-4-hydrogen", provider_name="gemini") == "xhigh"
    assert map_effort_for_model("xhigh", model_name="gemini-4-carbon", provider_name="gemini") == "high"
    assert map_effort_for_model("xhigh", model_name="gemini-4-argon", provider_name="gemini") == "high"
    assert map_effort_for_model("xhigh", model_name="google/gemini-4-neon", provider_name="openrouter") == "xhigh"
    assert map_effort_for_model("xhigh", model_name="google/gemini-4-hydrogen", provider_name="openrouter") == "xhigh"
    assert map_effort_for_model("xhigh", model_name="google/gemini-4-carbon", provider_name="openrouter") == "high"
    assert map_effort_for_model("xhigh", model_name="google/gemini-4-argon", provider_name="openrouter") == "high"
    assert map_effort_for_model("minimal", model_name="gemini-3.8-flash", provider_name="antigravity") == "low"

    from types import SimpleNamespace
    from monika.infrastructure.providers.gemini.auth_cooldown import set_thinking_budget_and_level
    from monika.infrastructure.providers.gemini.request_builder import build_thinking_config

    neon_obj = SimpleNamespace(
        model="gemini-4-neon",
        resolved_model="gemini-4-neon",
        thinking_level="xhigh",
        resolved_thinking_level="XHIGH",
        thinking_budget=16000,
    )
    carbon_obj = SimpleNamespace(
        model="gemini-4-carbon",
        resolved_model="gemini-4-carbon",
        thinking_level="xhigh",
        resolved_thinking_level="HIGH",
        thinking_budget=16000,
    )
    argon_obj = SimpleNamespace(
        model="gemini-4-argon",
        resolved_model="gemini-4-argon",
        thinking_level="xhigh",
        resolved_thinking_level="HIGH",
        thinking_budget=16000,
    )
    assert build_thinking_config(neon_obj, thinking_level_override="xhigh") == {"thinkingLevel": "XHIGH"}
    assert build_thinking_config(carbon_obj, thinking_level_override="xhigh") == {"thinkingLevel": "HIGH"}
    assert build_thinking_config(argon_obj, thinking_level_override="xhigh") == {"thinkingLevel": "HIGH"}
    assert build_thinking_config(neon_obj, thinking_level_override="unknown") == {"thinkingLevel": "XHIGH"}
    set_thinking_budget_and_level(neon_obj, 16000)
    assert neon_obj.resolved_thinking_level == "XHIGH"
    set_thinking_budget_and_level(carbon_obj, 16000)
    assert carbon_obj.resolved_thinking_level == "HIGH"


@pytest.mark.asyncio
async def test_antigravity_provider_classify_json_propagates_429_and_403_for_failover():
    from monika.infrastructure.providers.antigravity_provider import AntigravityProvider
    from monika.infrastructure.providers.circuit_breaker import ProviderCircuitBreaker
    from monika.infrastructure.providers.fallback_wrapper import FallbackClientWrapper
    from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error

    err_429 = RuntimeError("429 model rate limit: Antigravity bridge busy serving another role")
    reason_429, _ = classify_error(err_429)
    assert reason_429 == FailoverReason.RATE_LIMIT_MODEL

    err_403 = RuntimeError("403 permission denied: Antigravity model_entitlement rejected")
    reason_403, _ = classify_error(err_403)
    assert reason_403 == FailoverReason.MODEL_ENTITLEMENT

    ag_client = AntigravityProvider(
        model="gemini-3.8-flash",
        api_key="tok",
        settings={"llm": {"providers": {"antigravity": {"enabled": True, "max_retries": 0}}}},
    )
    ag_client.generate_content = MagicMock(side_effect=err_429)
    with pytest.raises(RuntimeError, match="429 model rate limit"):
        await ag_client.classify_json("hello", schema={"type": "object"})

    ProviderCircuitBreaker.reset()
    try:
        test_settings = {
            "llm": {
                "providers": {
                    "antigravity": {"enabled": True, "max_retries": 0},
                    "openrouter": {"enabled": True},
                },
                "task_roles": {
                    "stage2_per_asset_primary": {
                        "primary": "gemini-3.8-flash",
                        "fallback_1": "openrouter/free",
                        "provider": {"primary": "antigravity", "fallback_1": "openrouter"},
                    }
                },
            }
        }
        wrapper = LLMFactory(settings=test_settings).get_client_for_task("stage2_per_asset_primary")
        assert isinstance(wrapper, FallbackClientWrapper)
        fallback_client = MagicMock()
        fallback_client.provider_name = "openrouter"
        fallback_client.model = "openrouter/free"
        fallback_client.supports_non_streaming = True
        fallback_client.classify_json = AsyncMock(return_value={"ok": True})

        async def _mock_slot(slot_name: str, model: str):
            if slot_name == "primary":
                return ag_client, "stage2_per_asset_primary", False
            return fallback_client, "stage2_per_asset_primary", True

        ag_client.generate_content = AsyncMock(side_effect=err_403)
        with patch(
            "monika.infrastructure.providers.failover.wrapper.create_and_configure_slot_client",
            new=lambda _w, slot_name, model: _mock_slot(slot_name, model),
        ):
            out = await wrapper.classify_json("hello", schema={"type": "object"})
            assert out.get("ok") is True
            assert out.get("_is_fallback") is True
            assert out.get("model_used") == "openrouter/free"
            assert ProviderCircuitBreaker.is_model_blacklisted("antigravity", "gemini-3.8-flash") is True
    finally:
        ProviderCircuitBreaker.reset()
        FallbackClientWrapper._shared_role_slot_cooldowns.pop("stage2_per_asset_primary", None)


def test_gemini_provider_no_longer_uses_ya29_oauth_tokens():
    settings = {"llm": {"providers": {"gemini": {}}}}
    with patch("monika.core.security.credential_vault.vault.get_secret", return_value=None):
        with patch.dict("os.environ", {}, clear=True):
            provider = GeminiProvider(model="gemini-4-argon", settings=settings)
            assert not provider.paid_api_key
            assert provider._is_paid_key("ya29.a0AfH6SMTestMockAccessToken") is False
            assert not provider._get_api_key()


def test_gemini_rate_limiter_argon_and_free_keys():
    with patch.dict("os.environ", {"GEMINI_API_KEYS": "k1,k2,k3,k4,k5"}, clear=True):
        # 5 keys -> flash lite quota is 500 * 5 = 2500 RPD, 15 * 5 = 75 RPM
        lite_quota = get_quota_for_model("gemini-3.5-flash-lite")
        assert lite_quota["rpd"] == 2500
        assert lite_quota["rpm"] == 75

        # Argon is treated with pro quota (10000 RPD, 360 RPM)
        argon_quota = get_quota_for_model("gemini-4-argon")
        assert argon_quota["rpd"] == 10000
        assert argon_quota["rpm"] == 360


def test_antigravity_profile_routing_headers_and_pricing() -> None:
    from decimal import Decimal
    from monika.core.analytics.pricing import CanonicalUsage, cost_decimal_from_canonical, is_free_tier, is_paid_model
    from monika.infrastructure.providers.antigravity_provider import AntigravityProvider
    from monika.infrastructure.providers.factory.provider_resolver import split_provider_prefix

    assert split_provider_prefix("antigravity@acct_b:gemini-3.8-flash") == ("antigravity@acct_b", "gemini-3.8-flash")
    assert split_provider_prefix("agy@backup/claude-sonnet-4-6") == ("antigravity@backup", "claude-sonnet-4-6")

    # Pricing: oauth-personal is $0 free tier; gemini-api-key & agent-platform are paid
    assert is_free_tier("gemini-3.8-flash", "antigravity", auth_method="oauth-personal") is True
    assert is_paid_model("gemini-3.8-flash", "antigravity@acct_b", auth_method="oauth-personal") is False
    assert is_paid_model("gemini-3.8-flash", "antigravity@acct_b", auth_method="gemini-api-key") is True
    assert is_paid_model("gemini-3.8-flash", "antigravity@acct_b", auth_method="agent-platform") is True
    usage = CanonicalUsage.from_counts(input_tokens=1000, output_tokens=500)
    assert cost_decimal_from_canonical(
        "gemini-3.8-flash", usage, "antigravity@acct_b", auth_method="oauth-personal"
    ) == Decimal("0")
    assert cost_decimal_from_canonical(
        "gemini-3.8-flash", usage, "antigravity@acct_b", auth_method="gemini-api-key"
    ) > Decimal("0")

    # Persistent profile header across init & set_api_key
    with patch(
        "monika.infrastructure.auth.antigravity_bridge_launcher.ensure_antigravity_bridge_running",
        return_value=8765,
    ):
        prov = AntigravityProvider(
            model="gemini-3.8-flash",
            profile_id="acct_b",
            antigravity_auth_method="oauth-personal",
            api_key="bridge-tok",
            base_url="http://127.0.0.1:8765/v1",
        )
        assert prov.profile_id == "acct_b"
        assert prov._default_headers == {"X-Monika-Antigravity-Profile": "acct_b"}
        prov.set_api_key("new-tok")
        assert prov._default_headers == {"X-Monika-Antigravity-Profile": "acct_b"}
        assert prov.client is not None
        assert prov.client.default_headers.get("X-Monika-Antigravity-Profile") == "acct_b"
        assert prov._get_provider_name() == "antigravity"

    # Async methods, token refresh, hot-path header & v3 bridge version guard
    import asyncio
    from unittest.mock import AsyncMock
    from monika.infrastructure.providers.openai.client import OpenAIProvider

    with patch(
        "monika.infrastructure.auth.antigravity_bridge.get_antigravity_bridge_token", return_value="rotated-tok"
    ):
        prov_auto = AntigravityProvider(
            model="gemini-3.8-flash",
            profile_id="acct_b",
            base_url="http://127.0.0.1:8765/v1",
            role="stage1",
        )
        prov_auto._refresh_local_bridge_token()
        with patch(
            "monika.infrastructure.auth.antigravity_bridge.get_antigravity_bridge_token", return_value="rotated-2"
        ):
            prov_auto._refresh_local_bridge_token()
            assert prov_auto.api_key == "rotated-2"

        # Stale pre-v3 bridge fails closed; offline bridge passes without error
        with patch(
            "monika.infrastructure.auth.antigravity_bridge.check_antigravity_bridge_health",
            return_value={"running": True, "version": "2.9.0"},
        ):
            with pytest.raises(RuntimeError, match="v3.0.0\\+ required"):
                asyncio.run(prov_auto._ensure_v3_bridge_if_named())

        with patch(
            "monika.infrastructure.auth.antigravity_bridge.check_antigravity_bridge_health",
            return_value={"running": False},
        ):
            asyncio.run(prov_auto._ensure_v3_bridge_if_named())
        prov_auto._v3_verified = False

        from monika.infrastructure.providers.antigravity_provider import HOT_PATH_ROLES

        if HOT_PATH_ROLES:
            prov_auto.role = next(iter(HOT_PATH_ROLES))

        with (
            patch(
                "monika.infrastructure.auth.antigravity_bridge.check_antigravity_bridge_health",
                return_value={"running": True, "version": "3.0.0"},
            ),
            patch.object(OpenAIProvider, "generate", new_callable=AsyncMock, return_value="ok_gen"),
            patch.object(OpenAIProvider, "generate_content", new_callable=AsyncMock, return_value="ok_gc"),
            patch.object(OpenAIProvider, "run_tool_agent", new_callable=AsyncMock, return_value="ok_ta"),
            patch.object(OpenAIProvider, "classify_json", new_callable=AsyncMock, return_value={"ok": True}),
        ):
            assert asyncio.run(prov_auto.generate("hi")) == "ok_gen"
            assert asyncio.run(prov_auto.generate_content("sys", "usr")) == "ok_gc"
            assert asyncio.run(prov_auto.run_tool_agent([], [], "sys")) == "ok_ta"
            assert asyncio.run(prov_auto.classify_json("sys", "usr")) == {"ok": True}

    # Additional branch coverage for pricing, capability lookup, provider_resolver, classifier, and registry
    from monika.core.analytics.pricing import get_price
    from monika.infrastructure.providers.capability_resolution.lookup import get_model_capabilities
    from monika.infrastructure.providers.factory.provider_resolver import (
        is_model_paid as resolver_is_model_paid,
        resolve_provider,
        resolve_thinking_level,
    )
    from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error
    from monika.infrastructure.providers.provider_registry import ProviderRegistry

    assert get_price("antigravity@acct_b:gemini-3.8-flash", auth_method="gemini-api-key").input > 0
    assert get_price("antigravity@acct_b/gemini-3.8-flash", auth_method="gemini-api-key").input > 0
    assert get_price("antigravity@acct_b", auth_method="gemini-api-key").input == 0

    assert get_model_capabilities("antigravity@acct_b:gemini-3.8-flash").max_output_tokens > 0
    assert get_model_capabilities("antigravity@acct_b/gemini-3.8-flash").max_output_tokens > 0
    assert get_model_capabilities("antigravity@acct_b").max_output_tokens > 0

    settings_ag = {
        "llm": {
            "providers": {
                "antigravity": {
                    "profiles": {
                        "acct_b": {"auth_method": "gemini-api-key", "api_key_env": "ANTIGRAVITY_GEMINI_API_KEY"},
                        "disabled_p": {"auth_method": "oauth-personal", "enabled": False},
                    }
                }
            },
            "model_catalog": {"gemini-3.8-flash": {"provider": "antigravity"}},
        }
    }
    assert (
        resolve_provider(
            "gemini-3.8-flash",
            settings_ag["llm"]["providers"],
            settings_ag["llm"]["model_catalog"],
            role_config={"provider": "antigravity@acct_b"},
            slot_name="primary",
        )
        == "antigravity@acct_b"
    )
    assert (
        resolver_is_model_paid(
            "antigravity@missing:gemini-3.8-flash",
            settings_ag["llm"]["providers"],
            settings_ag["llm"]["model_catalog"],
        )
        is False
    )
    assert (
        resolve_thinking_level("gemini-3.8-flash", {"thinking": {"antigravity": "medium"}}, "antigravity@acct_b", {})
        == "medium"
    )

    reason, _ = classify_error(RuntimeError("403 unauthorized: Antigravity account VALIDATION_REQUIRED"))
    assert reason == FailoverReason.AUTH_PERMANENT

    assert ProviderRegistry.create_client("antigravity@disabled_p", "gemini-3.8-flash", settings_ag, {}) is None
