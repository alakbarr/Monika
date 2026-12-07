"""Verify tiered pricing behavior dynamically via UDMC ModelCatalogStore."""

from pathlib import Path

import pytest
import yaml

from monika.core.analytics.pricing import Price, PricingTier, cost_usd
from monika.core.models.schema import ModelCatalogDocument, ModelSpec, PricingSpec, PricingTierSpec, ProviderSpec
from monika.core.models.store import ModelCatalogStore


def test_pricing_tier_calculation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify tiered pricing applies base rate up to threshold and tier rate beyond."""
    tier = PricingTier(
        threshold_tokens=100_000,
        input_rate=1.0,
        cached_input_rate=0.1,
        output_rate=5.0,
    )
    custom_price = Price(input=2.0, cached_input=0.2, output=10.0, tier=tier)
    assert custom_price.effective_cache_write == 2.5

    doc = ModelCatalogDocument(
        providers={"openrouter": ProviderSpec(id="openrouter", display_name="OpenRouter", kind="router")},
        models={
            "test-tiered-model": ModelSpec(
                id="test-tiered-model",
                provider="openrouter",
                wire_model="test-tiered-model",
                pricing=PricingSpec(
                    input_per_1m=2.0,
                    cached_read_per_1m=0.2,
                    output_per_1m=10.0,
                    tier=PricingTierSpec(
                        threshold_tokens=100_000,
                        input_rate=1.0,
                        cached_input_rate=0.1,
                        output_rate=5.0,
                    ),
                ),
            )
        },
    )
    models_file = tmp_path / "models.yaml"
    models_file.write_text(yaml.safe_dump(doc.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    store = ModelCatalogStore(models_path=models_file, seed_path=tmp_path / "seed.yaml")
    monkeypatch.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: store))

    c_under = cost_usd("test-tiered-model", input_tokens=50_000, output_tokens=0)
    assert c_under == 0.10

    c_over = cost_usd("test-tiered-model", input_tokens=150_000, output_tokens=0)
    assert c_over == 0.25
