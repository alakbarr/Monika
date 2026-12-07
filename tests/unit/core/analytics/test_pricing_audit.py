"""
Unit test untuk pricing and prompt caching discount calculation,
serta audit kelengkapan 100% model di UDMC seed catalog & settings.example.yaml.
"""

from pathlib import Path
import yaml

import monika.core.analytics.pricing as benchmark_pricing
from monika.core.analytics.pricing import cost_usd, get_price
from monika.core.models.store import ModelCatalogStore
from monika.core.paths import get_models_seed_path


def test_pricing_without_cache():
    cost = cost_usd("claude-sonnet-5", input_tokens=1_000_000, output_tokens=1_000_000, cached_tokens=0)
    assert cost == 12.0


def test_pricing_with_cache():
    cost = cost_usd("claude-sonnet-5", input_tokens=1_000_000, output_tokens=1_000_000, cached_tokens=500_000)
    assert cost == 11.10


def test_pricing_free_tier():
    assert cost_usd("z-ai/glm-5.2:free", input_tokens=1_000_000, output_tokens=1_000_000) == 0.0
    assert cost_usd("groq-compound", input_tokens=1_000_000, output_tokens=1_000_000) == 0.0
    assert cost_usd("llama3.2", input_tokens=1_000_000, output_tokens=1_000_000) == 0.0
    assert cost_usd("ox-alpha", input_tokens=1_000_000, output_tokens=1_000_000) == 0.0
    assert cost_usd("gemini-3.5-flash-lite", 1_000_000, 1_000_000, provider="gemini") == 0.0
    assert cost_usd("gemini-3.5-flash", 1_000_000, 1_000_000, provider="gemini") == 0.0
    assert cost_usd("groq-compound", 1_000_000, 1_000_000, provider="groq") == 0.0
    assert cost_usd("llama3.2", 1_000_000, 1_000_000, provider="ollama") == 0.0
    assert cost_usd("claude-sonnet-5", 1_000_000, 1_000_000, is_direct_free_tier=True) == 0.0


def test_specific_model_pricing_accuracy():
    """Menguji akurasi harga model-model kunci dari berbagai provider via UDMC catalog."""
    assert cost_usd("kimi-k3", 1_000_000, 1_000_000) == 18.0
    assert cost_usd("moonshotai/kimi-k3", 1_000_000, 1_000_000) == 18.0
    assert cost_usd("qwen3.8-max", 1_000_000, 1_000_000) == 8.0
    assert cost_usd("grok-4.5", 1_000_000, 1_000_000) == 18.0
    assert cost_usd("mimo-v2.5-pro", 1_000_000, 1_000_000) == 2.50
    assert cost_usd("deepseek-v4-pro", 1_000_000, 1_000_000) == 2.64
    assert cost_usd("gemini-3.5-flash-lite", 1_000_000, 1_000_000, is_direct_free_tier=False) == 2.80


def test_all_settings_yaml_models_covered():
    """Memverifikasi 100% model di UDMC catalog & task_roles settings.example.yaml memiliki harga valid."""
    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    settings_path = repo_root / "config" / "settings.example.yaml"
    cfg = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    snap = ModelCatalogStore(
        models_path=repo_root / "config" / "nonexistent.yaml", seed_path=get_models_seed_path()
    ).get_snapshot()
    assert len(snap.document.models) > 0

    for model_name in snap.document.models:
        price = get_price(model_name)
        assert price is not None and price.input >= 0.0 and price.output >= 0.0
        assert cost_usd(model_name, 1000, 1000) >= 0.0

    for role_cfg in cfg.get("llm", {}).get("task_roles", {}).values():
        if isinstance(role_cfg, dict) and isinstance(role_cfg.get("primary"), str):
            assert get_price(role_cfg["primary"]).input >= 0.0


def test_benchmark_pricing_backward_compatibility():
    assert benchmark_pricing.cost_usd("claude-sonnet-5", 1000, 1000) == cost_usd("claude-sonnet-5", 1000, 1000)
    assert benchmark_pricing.get_price("kimi-k3") == get_price("kimi-k3")
    assert "claude-opus-5" in ModelCatalogStore.get_instance().get_snapshot().model_index
