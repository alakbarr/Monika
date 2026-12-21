"""Unit tests for official gemini-helium-* ACP wire IDs and cross-layer family parity."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from monika.core.analytics.pricing import is_paid_model
from monika.infrastructure.auth.acp_protocol import _FALLBACK_ACP_MODELS, resolve_model_with_effort
from monika.infrastructure.llm.rate_limiting.credit_balance_tracker import CreditBalanceTracker
from monika.infrastructure.llm.rate_limiting.gemini_quota_catalog import DEFAULT_CORE_GEMINI_MODELS
from monika.infrastructure.providers.capability_resolution.context_limits import map_effort_for_model
from monika.infrastructure.providers.factory.provider_resolver import is_model_compatible_with_provider
from monika.infrastructure.providers.gemini_protocol import supports_gemini_xhigh_thinking

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())


def test_gemini_helium_acp_fallback_and_alias_normalization() -> None:
    for eff in ("low", "medium", "high", "xhigh"):
        assert f"gemini-helium-{eff}" in _FALLBACK_ACP_MODELS
        assert f"gemini-4-helium-{eff}" not in _FALLBACK_ACP_MODELS
        assert resolve_model_with_effort(f"gemini-4-helium-{eff}") == (f"gemini-helium-{eff}", eff)
        assert resolve_model_with_effort(f"gemini-helium-{eff}") == (f"gemini-helium-{eff}", eff)

    assert resolve_model_with_effort("gemini-4-helium-low", {"reasoning_effort": "xhigh"}) == (
        "gemini-helium-xhigh",
        "xhigh",
    )
    assert resolve_model_with_effort("gemini-4-helium-antigravity") == ("gemini-helium-medium", "medium")


def test_gemini_helium_models_seed_and_tauri_mirror_parity() -> None:
    canonical = REPO_ROOT / "config" / "models.seed.yaml"
    tauri_mirror = REPO_ROOT / "apps" / "monika-native" / "src-tauri" / "runtime" / "config_seed" / "models.seed.yaml"
    if tauri_mirror.is_file():
        assert canonical.read_bytes() == tauri_mirror.read_bytes()

    models = yaml.safe_load(canonical.read_text(encoding="utf-8"))["models"]
    for eff in ("low", "medium", "high", "xhigh"):
        key = f"gemini-helium-{eff}"
        assert key in models
        assert f"gemini-4-helium-{eff}" not in models
        entry = models[key]
        assert entry["id"] == key
        assert entry["wire_model"] == key
        assert entry["provider"] == "antigravity"
        assert entry["provider_wire_models"] == {"antigravity": key}
        assert f"gemini-4-helium-{eff}" in entry["aliases"]
    assert "gemini-helium-antigravity" in models["gemini-helium-medium"]["aliases"]


def test_gemini_helium_effort_resolver_protocol_and_pricing_parity() -> None:
    assert map_effort_for_model("xhigh", model_name="google/gemini-helium-xhigh", provider_name="openrouter") == "xhigh"
    assert map_effort_for_model("max", model_name="gemini-helium", provider_name="9router") == "xhigh"
    assert map_effort_for_model("xhigh", model_name="gemini-helium-xhigh", provider_name="antigravity") == "xhigh"
    assert map_effort_for_model("max", model_name="gemini-helium", provider_name="gemini") == "xhigh"

    assert is_model_compatible_with_provider("helium-preview", "antigravity", {"helium-preview": {}}) is True
    assert is_model_compatible_with_provider("gemini-helium-xhigh", "antigravity", {}) is True
    assert supports_gemini_xhigh_thinking("gemini-helium-xhigh") is True
    assert is_paid_model("gemini-helium", provider="gemini") is False
    assert "gemini-helium" in DEFAULT_CORE_GEMINI_MODELS


@pytest.mark.asyncio
async def test_credit_balance_tracker_includes_gemini_helium_label() -> None:
    fake_result = MagicMock()
    fake_result.all.return_value = []
    fake_session = MagicMock()
    fake_session.execute = AsyncMock(return_value=fake_result)

    out = await CreditBalanceTracker.get_daily_quota_summary(session=fake_session)
    assert "gemini-helium" in out
    assert out["gemini-helium"]["label"] == "Gemini Helium"
