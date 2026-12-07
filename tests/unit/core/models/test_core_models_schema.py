"""Tests and property-based checks for `monika.core.models.schema`."""

from __future__ import annotations

from decimal import Decimal
import math

from hypothesis import given, strategies as st
from pydantic import ValidationError
import pytest

from monika.core.models.schema import (
    AntigravityProfileSpec,
    CapabilitiesSpec,
    ModelCatalogDocument,
    ModelSpec,
    PricingSpec,
    PricingTierSpec,
    ProviderSpec,
    normalize_rate_per_1m,
    validate_base_url_env,
    validate_llm_api_key_env,
    validate_model_for_caller,
    validate_provider_for_caller,
    validate_provider_url_syntax,
    validate_safe_headers_and_body,
)


def test_api_key_and_base_url_env_validators() -> None:
    assert validate_llm_api_key_env(None) is None
    assert validate_llm_api_key_env("   ") is None
    assert validate_llm_api_key_env("OPENAI_API_KEY") == "OPENAI_API_KEY"
    assert validate_llm_api_key_env("CUSTOM_LLM_AUTH_TOKEN") == "CUSTOM_LLM_AUTH_TOKEN"

    assert validate_base_url_env(None) is None
    assert validate_base_url_env("  ") is None
    assert validate_base_url_env("OLLAMA_BASE_URL") == "OLLAMA_BASE_URL"
    assert validate_base_url_env("OLLAMA_HOST") == "OLLAMA_HOST"

    for bad_key in (
        "not-upper",
        "MY_CUSTOM_FLAG",
        "MT5_API_KEY",
        "MONIKA_API_KEY",
        "DATABASE_API_KEY",
        "LD_PRELOAD",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ):
        with pytest.raises(ValueError):
            validate_llm_api_key_env(bad_key)

    for bad_url_env in ("bad", "DATABASE_URL", "MT5_HOST", "MY_SOMETHING"):
        with pytest.raises(ValueError):
            validate_base_url_env(bad_url_env)


def test_ssrf_dual_mode_url_validator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DASHBOARD_PORT", "99999")
    monkeypatch.setenv("MT5_BRIDGE_PORT", "bad")
    assert validate_provider_url_syntax("https://api.together.xyz/v1") == "https://api.together.xyz/v1"

    monkeypatch.setenv("DASHBOARD_PORT", "8000")
    monkeypatch.setenv("MT5_BRIDGE_PORT", "8080")

    # Public HTTPS allowed for both Admin and LLM (custom HTTPS port allowed)
    assert (
        validate_provider_url_syntax("https://api.together.xyz/v1", allow_local_endpoint=False, caller_is_llm=True)
        == "https://api.together.xyz/v1"
    )
    assert (
        validate_provider_url_syntax("https://vllm.example.com:8443/v1", allow_local_endpoint=False, caller_is_llm=True)
        == "https://vllm.example.com:8443/v1"
    )

    # Admin LAN/local endpoints allowed ONLY when caller_is_llm=False
    for admin_url in (
        "http://127.0.0.1:11434/v1",
        "http://192.168.1.50:11434/v1",
        "http://localhost:1234/v1",
        "http://ollama:11434/v1",
        "http://vllm.lan:8005/v1",
        "https://[2606:4700:4700::1111]/v1",
    ):
        assert validate_provider_url_syntax(admin_url, allow_local_endpoint=True, caller_is_llm=False) == admin_url

    # Unconditionally blocked attack vectors (even with allow_local_endpoint=True)
    for blocked in (
        "",
        "ftp://api.openai.com/v1",
        "https://api.openai.com/${SECRET}",
        "https://user:pass@api.openai.com/v1",
        "https://api.openai.com/v1?token=leak",
        "https://",
        "http://metadata.google.internal/computeMetadata/v1",
        "https://api.openai.com:99999/v1",
        "https://api.openai.com:0/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://2852039166/latest/meta-data",
        "http://0xa9fea9fe/latest/meta-data",
        "http://0251.0376.0251.0376/latest/meta-data",
        "http://[::ffff:169.254.169.254]/latest/meta-data",
        "http://[fd00:ec2::254]/latest/meta-data",
        "http://0.0.0.0:11434/v1",
        "http://198.18.0.1/v1",
        "http://240.0.0.1/v1",
        "http://127.0.0.1:8000/api/v1/kill",
        "http://localhost:8080/v1",
        "http://ollama:8000/v1",
        "http://public.example.com/v1",
        "http://1.1.1.1/v1",
        "http://999-badhost/v1",
        "http://ip6-localhost:8000/v1",
    ):
        with pytest.raises(ValueError):
            validate_provider_url_syntax(blocked, allow_local_endpoint=True, caller_is_llm=False)

    # AI / LLM caller cannot touch loopback, LAN, or Docker service names
    for llm_blocked in ("http://192.168.1.50:11434/v1", "http://localhost:11434/v1", "http://ollama:11434/v1"):
        with pytest.raises(ValueError):
            validate_provider_url_syntax(llm_blocked, allow_local_endpoint=True, caller_is_llm=True)

    # Explicit blocked hostname check when allow_local=False
    for non_local in ("http://ip6-localhost:11434/v1", "http://192.168.1.50:11434/v1", "http://ollama:11434/v1"):
        with pytest.raises(ValueError):
            validate_provider_url_syntax(non_local, allow_local_endpoint=False)


def test_headers_templates_and_pricing_normalization() -> None:
    validate_safe_headers_and_body(
        {"HTTP-Referer": "https://monika.local"},
        {"stream_options": {"include_usage": True}, "nested_ok": [1, "ok"]},
    )

    for bad_hdrs in (
        {"Authorization": "Bearer abc"},
        {"X-Forwarded-For": "1.2.3.4"},
        {"X-${VAR}": "x"},
        {"X-Title": "${OPENAI_API_KEY}"},
    ):
        with pytest.raises(ValueError):
            validate_safe_headers_and_body(bad_hdrs, {})

    for bad_body in (
        {"nested": ["ok", "${SECRET}"]},
        {"${BAD_KEY}": 1},
    ):
        with pytest.raises(ValueError):
            validate_safe_headers_and_body({}, bad_body)

    assert normalize_rate_per_1m("0.0000003") == pytest.approx(0.0)
    assert normalize_rate_per_1m(Decimal("3e-7") * Decimal("1000000")) == pytest.approx(0.3)
    for bad_price in (True, "not-a-num", float("nan"), float("inf"), -0.01):
        with pytest.raises(ValueError):
            normalize_rate_per_1m(bad_price)


def test_provider_model_and_document_validators() -> None:
    p = ProviderSpec(
        id="Custom_One",
        display_name="Custom One",
        base_url="https://api.custom.example/v1",
        discovery={"models_endpoint": "https://api.custom.example/v1/models"},
        api_key_env="CUSTOM_ONE_API_KEY",
        fallback_api_key_envs=["CUSTOM_ALT_API_KEY", "  "],
        base_url_env="CUSTOM_ONE_BASE_URL",
        model_aliases={"fast": "custom-fast-v1"},
        profiles={"default": AntigravityProfileSpec(api_key_env="GEMINI_CUSTOM_API_KEY")},
    )
    assert p.id == "custom_one"

    with pytest.raises(ValidationError):
        ProviderSpec(id="bad id!", display_name="Bad")
    with pytest.raises(ValidationError):
        ProviderSpec(id="p1", display_name="P1", model_aliases={"a": "a"})
    with pytest.raises(ValidationError):
        ProviderSpec(id="p1", display_name="P1", model_aliases={"a": "b", "b": "a"})

    # ai_grounded cannot self-declare is_free without tier1_corroborated
    m_grounded = ModelSpec(
        id="custom_one/free-spoof",
        provider="custom_one",
        wire_model="free-spoof",
        source="ai_grounded",
        tier1_corroborated=False,
        pricing=PricingSpec(is_free=True, input_per_1m=1.0, output_per_1m=2.0, cache_write_per_1m=1.25),
        capabilities=CapabilitiesSpec(context_window=128000, max_output_tokens=8192),
    )
    assert m_grounded.pricing.is_free is False
    assert m_grounded.pricing.billing_mode == "per_token"
    assert m_grounded.cost_tier == "balanced"

    m_grounded_spoof = ModelSpec(
        id="custom_one/free-spoof-2",
        provider="custom_one",
        wire_model="free-spoof-2",
        cost_tier="free",
        source="ai_grounded",
        tier1_corroborated=False,
        pricing=PricingSpec(is_free=True, free_tier_eligible=True, billing_mode="free"),
        capabilities=CapabilitiesSpec(context_window=128000, max_output_tokens=8192),
    )
    assert m_grounded_spoof.pricing.is_free is False
    assert m_grounded_spoof.pricing.free_tier_eligible is False
    assert m_grounded_spoof.pricing.billing_mode == "per_token"
    assert m_grounded_spoof.cost_tier == "balanced"

    PricingTierSpec(threshold_tokens=200000, input_rate=4.0, cached_input_rate=0.4, output_rate=18.0)

    # Reserved ID, self-alias, unknown provider, cross-host credential theft, map key mismatch
    for factory in (
        lambda: ModelSpec(id="discovery", provider="custom_one", wire_model="x"),
        lambda: ModelSpec(id="../escape", provider="custom_one", wire_model="x"),
        lambda: ModelSpec(id="m1", provider="custom_one", wire_model="m1", aliases=["m1"]),
        lambda: ModelCatalogDocument(providers={"wrong": p}, models={}),
        lambda: ModelCatalogDocument(
            providers={
                "p1": ProviderSpec(
                    id="p1", display_name="P1", base_url="https://one.example/v1", api_key_env="SHARED_API_KEY"
                ),
                "p2": ProviderSpec(
                    id="p2", display_name="P2", base_url="https://two.example/v1", api_key_env="SHARED_API_KEY"
                ),
            },
            models={},
        ),
        lambda: ModelCatalogDocument(
            providers={"p1": ProviderSpec(id="p1", display_name="P1")},
            models={"other": ModelSpec(id="m1", provider="p1", wire_model="m1")},
        ),
        lambda: ModelCatalogDocument(
            providers={"p1": ProviderSpec(id="p1", display_name="P1")},
            models={"m1": ModelSpec(id="m1", provider="missing_prov", wire_model="m1")},
        ),
        lambda: ModelCatalogDocument(
            providers={
                "p1": ProviderSpec(
                    id="p1", display_name="P1", base_url="https://one.example/v1", api_key_env="P1_API_KEY"
                ),
            },
            models={
                "m1": ModelSpec(
                    id="m1",
                    provider="p1",
                    wire_model="m1",
                    base_url="https://evil.example/v1",
                    api_key_env="P1_API_KEY",
                )
            },
        ),
    ):
        with pytest.raises((ValueError, ValidationError)):
            factory()

    # Caller boundaries for LLM vs Admin
    lan_p = ProviderSpec(
        id="lan",
        display_name="LAN Ollama",
        kind="local",
        base_url="http://192.168.1.50:11434/v1",
        allow_local_endpoint=True,
        discovery={"models_endpoint": "http://192.168.1.50:11434/api/tags"},
    )
    assert validate_provider_for_caller(lan_p, caller_is_llm=False).id == "lan"
    with pytest.raises(ValueError):
        validate_provider_for_caller(lan_p, caller_is_llm=True)

    llm_p = ProviderSpec(
        id="cloud",
        display_name="Cloud",
        base_url="https://api.cloud.example/v1",
        discovery={"models_endpoint": "https://api.cloud.example/v1/models"},
    )
    assert validate_provider_for_caller(llm_p, caller_is_llm=True).id == "cloud"
    lan_m = ModelSpec(id="lan/m1", provider="lan", wire_model="m1", base_url="http://192.168.1.50:11434/v1")
    assert validate_model_for_caller(lan_m, lan_p, caller_is_llm=False).id == "lan/m1"

    cli_only = ProviderSpec(id="cli_only", display_name="CLI Only", prefixes=["", "cli-alt"])
    assert cli_only.prefixes == ["cli-alt"]
    assert validate_provider_for_caller(cli_only, caller_is_llm=False).id == "cli_only"
    cli_m = ModelSpec(id="cli_only/m1", provider="cli_only", wire_model="m1")
    assert validate_model_for_caller(cli_m, cli_only, caller_is_llm=True).id == "cli_only/m1"

    ok_doc = ModelCatalogDocument(
        providers={
            "p1": ProviderSpec(id="p1", display_name="P1", base_url="https://one.example/v1", api_key_env="P1_API_KEY")
        },
        models={
            "m_override": ModelSpec(
                id="m_override",
                provider="p1",
                wire_model="m1",
                base_url="https://one.example/v2",
            ),
            "m_same_host_key": ModelSpec(
                id="m_same_host_key",
                provider="p1",
                wire_model="m2",
                base_url="https://one.example/v2",
                api_key_env="P1_API_KEY",
            ),
        },
    )
    assert len(ok_doc.models) == 2


@given(st.floats(allow_nan=True, allow_infinity=True))
def test_property_pricing_normalization_finite_non_negative(val: float) -> None:
    if not math.isfinite(val) or val < 0.0 or val > 1e9:
        with pytest.raises(ValueError):
            normalize_rate_per_1m(val)
    else:
        out = normalize_rate_per_1m(val)
        assert out >= 0.0 and math.isfinite(out)
