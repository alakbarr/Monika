"""Unit tests covering UDMC catalog lookup edges across prompt tiers, cache warming, credentials, and rate limiters."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from monika.core.models.schema import (
    CapabilitiesSpec,
    ModelCatalogDocument,
    ModelSpec,
    PricingSpec,
    ProviderSpec,
    RateLimitSpec,
)
from monika.core.models.store import ModelCatalogStore
from monika.infrastructure.credentials.credential_pool import CredentialPool
from monika.infrastructure.llm import cache_warmer, prompt_tiers
from monika.infrastructure.llm.rate_limiting import (
    gemini_quota_catalog as gqc,
    groq_rate_limiter as grl,
    openrouter_rate_limiter as orl,
)
from monika.infrastructure.llm.rate_limiting.credit_balance_tracker import CreditBalanceTracker
from tests.conftest import create_mock_async_session


def _write_store(tmp_path: Path, doc: ModelCatalogDocument) -> ModelCatalogStore:
    m_path = tmp_path / "models.yaml"
    m_path.write_text(yaml.safe_dump(doc.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    return ModelCatalogStore(models_path=m_path, seed_path=tmp_path / "seed.yaml")


@pytest.mark.asyncio
async def test_catalog_rate_limiter_and_tier_edges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = ModelCatalogDocument(
        providers={
            "gemini": ProviderSpec(
                id="gemini",
                display_name="Gemini",
                base_url="https://generativelanguage.googleapis.com/v1beta",
            ),
            "groq": ProviderSpec(
                id="groq",
                display_name="Groq",
                base_url="https://api.groq.com/openai/v1",
            ),
            "openrouter": ProviderSpec(
                id="openrouter",
                display_name="OpenRouter",
                base_url="https://openrouter.ai/api/v1",
            ),
        },
        models={
            "small-free-m": ModelSpec(
                id="small-free-m",
                provider="openrouter",
                wire_model="small-free-m",
                cost_tier="free",
                pricing=PricingSpec(is_free=True),
                capabilities=CapabilitiesSpec(context_window=65536, supports_caching=False),
                rate_limits=RateLimitSpec(rpm=15, rpd=150),
            ),
            "or-partial-rl": ModelSpec(
                id="or-partial-rl",
                provider="openrouter",
                wire_model="or-partial-rl",
                rate_limits=RateLimitSpec(rpm=10, rpd=None),
            ),
            "gem-custom-free": ModelSpec(
                id="gem-custom-free",
                provider="gemini",
                wire_model="gem-custom-free",
                cost_tier="free",
                pricing=PricingSpec(is_free=True),
                capabilities=CapabilitiesSpec(context_window=128000, supports_caching=False),
                rate_limits=RateLimitSpec(rpm=12, min_dispatch_interval_seconds=0.25),
            ),
            "gem-inactive": ModelSpec(
                id="gem-inactive",
                provider="gemini",
                wire_model="gem-inactive",
                status="deprecated",
            ),
            "groq-custom": ModelSpec(
                id="groq-custom",
                provider="groq",
                wire_model="groq-custom",
                rate_limits=RateLimitSpec(rpm=40, rpd=800, tpm=10000, tpd=100000),
            ),
        },
    )
    store = _write_store(tmp_path, doc)
    monkeypatch.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: store))

    # 1. prompt_tiers catalog fallback & ctx<500k free flag & non-dict model section
    settings_mix = {
        "llm": {
            "models": {"org/small-free-m": "not-dict"},
            "model_catalog": {"small-free-m": {"cost_tier": "free", "context_window": 16384}},
        }
    }
    ctx_val, is_free_val = prompt_tiers._resolve_model_ctx_and_free("org/small-free-m", settings_mix)
    assert ctx_val == 16384
    assert is_free_val is True

    # Catalog entry present without cost_tier or valid context_window
    _, no_override_free = prompt_tiers._resolve_model_ctx_and_free(
        "small-free-m",
        {"llm": {"models": {"small-free-m": {"context_window": "bad"}}}},
    )
    assert no_override_free is True

    # Zero context_window edge in spec + cost_tier=="free" -> True without settings override
    zero_spec = MagicMock()
    zero_spec.capabilities.context_window = 0
    zero_spec.cost_tier = "free"
    zero_spec.pricing.is_free = True
    with monkeypatch.context() as mp:
        mp.setattr("monika.core.models.resolver.resolve_model_entry", lambda *_a, **_kw: ("z", zero_spec))
        _, z_free = prompt_tiers._resolve_model_ctx_and_free("z", None)
        assert z_free is True

    # 2. cache_warmer explicit supports_caching=False and unknown catalog model
    assert cache_warmer.is_replayable("small-free-m") is False
    assert cache_warmer.is_replayable("claude-unknown-family-x") is True

    # 3. groq & openrouter dynamic rate limits from RateLimitSpec
    gq = grl._resolve_groq_quota_per_key("groq-custom")
    assert gq["rpm"] == 40
    assert gq["rpd"] == 800
    assert grl._resolve_groq_quota_per_key("unknown-groq-model")["rpm"] > 0

    oq = orl._resolve_openrouter_quota_per_key("small-free-m", is_free=True)
    assert oq["rpm"] == 15
    assert oq["rpd"] == 150
    oq_partial = orl._resolve_openrouter_quota_per_key("or-partial-rl", is_free=False)
    assert oq_partial["rpm"] == 10
    assert orl.is_free_tier_model("small-free-m") is True

    # 4. gemini_quota_catalog: gem provider rate_limits=None branch + model min_dispatch_interval_seconds
    gqc.configure_from_settings({})
    q_gem = gqc.get_model_quota("gem-custom-free", tier="free")
    assert q_gem.min_dispatch_interval_seconds == pytest.approx(0.25)
    gqc._record_catalog_quota("gem-neg-iv", {"rpm": 10, "min_dispatch_interval_seconds": -1.0})
    assert gqc.get_model_quota("gem-neg-iv", tier="free").min_dispatch_interval_seconds == 0.0

    # 5. CreditBalanceTracker skips deprecated models and loads dynamic gemini/groq limits
    sess = create_mock_async_session()
    exec_res = MagicMock()
    exec_res.all.return_value = []
    sess.execute = AsyncMock(return_value=exec_res)
    quotas = await CreditBalanceTracker.get_daily_quota_summary(session=sess)
    assert "gem-inactive" not in quotas
    assert "gem-custom-free" in quotas
    assert quotas["groq-custom"]["rpd_limit"] == 800

    # 6. Graceful RuntimeError fallback paths when ModelCatalogStore fails
    failing_store = MagicMock()
    failing_store.get_snapshot.side_effect = RuntimeError("catalog offline")
    monkeypatch.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: failing_store))

    assert prompt_tiers._resolve_udmc_prompt_tier("gpt-5") is None
    with monkeypatch.context() as mp:
        seq_store = MagicMock()
        seq_store.get_snapshot.side_effect = [store.get_snapshot(), RuntimeError("catalog offline")]
        mp.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: seq_store))
        ctx_fb, free_fb = prompt_tiers._resolve_model_ctx_and_free("gpt-5", None)
        assert ctx_fb > 0 and free_fb is False
    assert cache_warmer.is_replayable("claude-sonnet-4-5") is True
    assert gqc.canonical_gemini_model_name("gemini-2.5-flash") == "gemini-2.5-flash"
    gqc.configure_from_settings({})
    assert grl._resolve_groq_quota_per_key("groq-custom")["rpm"] > 0
    assert orl.is_free_tier_model("nonfree-x") is False
    assert orl._resolve_openrouter_quota_per_key("nonfree-x", is_free=False)["rpm"] > 0
    fb_quotas = await CreditBalanceTracker.get_daily_quota_summary(session=sess)
    assert "gem-custom-free" not in fb_quotas and len(fb_quotas) > 0

    pool = CredentialPool(auto_init_env=False)
    assert pool.sync_from_catalog() >= 0
