# ==============================================================================
# File: tests/provider/test_opencode_provider.py
# ==============================================================================

"""Unit tests for OpenCode Go / Zen Provider."""

from unittest.mock import patch

from monika.infrastructure.providers.opencode.models import DEFAULT_OPENCODE_BASE_URL
from monika.infrastructure.providers.opencode.client import OpenCodeProvider
from monika.infrastructure.providers.provider_registry import ProviderRegistry


def test_opencode_provider_init_with_key():
    with patch("monika.core.security.credential_vault.vault.get_secret", return_value="oc_sk_mock_key"):
        provider = OpenCodeProvider(model="opencode-go/deepseek-v4.1-flash")
        assert provider.api_key == "oc_sk_mock_key"
        assert provider.base_url == DEFAULT_OPENCODE_BASE_URL
        assert provider.base_root == "https://opencode.ai/inference/go"
        assert provider.provider == "opencode"
        assert provider.provider_name == "opencode"


def test_opencode_provider_init_without_key():
    with patch("monika.core.security.credential_vault.vault.get_secret", return_value=None):
        with patch.dict("os.environ", {}, clear=True):
            provider = OpenCodeProvider(model="opencode-go/deepseek-v4.1-flash")
            assert provider.api_key is None
            assert provider.client is None


def test_opencode_provider_custom_base_url():
    provider = OpenCodeProvider(
        model="opencode-go/glm-5.3",
        api_key="oc_sk_custom",
        base_url="https://custom.opencode.proxy/openai/v1/",
    )
    assert provider.base_root == "https://custom.opencode.proxy"
    assert provider.base_url == "https://custom.opencode.proxy/openai/v1"


def test_opencode_provider_dialect_and_clamping_specs():
    p_ds = OpenCodeProvider(model="opencode-go/deepseek-v4.1-flash", api_key="oc_sk_test", thinking_level="high")
    assert p_ds.model_spec.dialect == "chat-completions"
    assert p_ds._clamp_reasoning_effort("high") == "high"

    p_muse = OpenCodeProvider(model="muse-spark-1.2-contributor", api_key="oc_sk_test", thinking_level="high")
    assert p_muse.model_spec.dialect == "responses"
    assert p_muse._clamp_tool_choice("required", True) is None

    p_luna = OpenCodeProvider(model="gpt-6-luna", api_key="oc_sk_test", thinking_level="max")
    assert p_luna.model_spec.dialect == "responses"
    assert p_luna.model_spec.supports_temperature is True
    assert p_luna._clamp_reasoning_effort("max") == "max"


def test_opencode_registered_in_provider_registry():
    assert ProviderRegistry.get("opencode") is not None
    assert ProviderRegistry.get("opencode_go") is not None
    assert ProviderRegistry.get("opencode-go") is not None
