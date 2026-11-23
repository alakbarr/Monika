# ==============================================================================
# File: tests/provider/test_codex_provider.py
# ==============================================================================

"""Unit tests for OpenAI Codex Provider."""

from unittest.mock import AsyncMock, patch

import pytest

from monika.infrastructure.auth.codex_device_flow import CodexCredentials
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.providers.codex_provider import CodexProvider


def test_codex_provider_init_with_credentials():
    creds = CodexCredentials(access_token="mock-token-123", account_id="acct-123", source="oauth_store")
    with (
        patch.dict("os.environ", {}, clear=True),
        patch("monika.infrastructure.providers.codex_provider.resolve_codex_credentials", return_value=creds),
    ):
        provider = CodexProvider(model="codex/gpt-5.3-codex")
        assert provider.api_key == "mock-token-123"
        assert provider.provider == "codex"
        assert provider.provider_name == "codex"
        assert provider.model == "gpt-5.3-codex"
        assert provider.supports_non_streaming is False
        assert provider.client is None
        assert provider._allow_openai_env_fallback is False


def test_codex_provider_init_without_credentials_ignores_openai_env():
    with (
        patch.dict("os.environ", {"OPENAI_API_KEY": "sk-openai-wrong-key"}, clear=True),
        patch("monika.infrastructure.providers.codex_provider.resolve_codex_credentials", return_value=None),
    ):
        provider = CodexProvider(model="gpt-5.3-codex")
        assert provider.api_key is None
        assert provider.client is None


@pytest.mark.asyncio
async def test_codex_provider_resolve_credentials_refreshes_and_fails_closed():
    initial = CodexCredentials(access_token="old-token", account_id="acct-1", source="oauth_store")
    refreshed = CodexCredentials(access_token="refreshed-token", account_id="acct-1", source="oauth_store")

    with (
        patch.dict("os.environ", {}, clear=True),
        patch("monika.infrastructure.providers.codex_provider.resolve_codex_credentials", return_value=initial),
    ):
        provider = CodexProvider(model="gpt-5.3-codex")
        assert provider.api_key == "old-token"

    with patch(
        "monika.infrastructure.providers.codex_provider.async_resolve_codex_credentials",
        new=AsyncMock(return_value=refreshed),
    ):
        creds = await provider._resolve_credentials(force_refresh=True)
        assert creds.access_token == "refreshed-token"
        assert creds.account_id == "acct-1"

    with patch(
        "monika.infrastructure.providers.codex_provider.async_resolve_codex_credentials",
        new=AsyncMock(return_value=None),
    ):
        with pytest.raises(APIStatusError) as exc_info:
            await provider._resolve_credentials(force_refresh=True)
        assert exc_info.value.status == 401
