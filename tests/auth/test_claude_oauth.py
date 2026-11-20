# ==============================================================================
# File: tests/auth/test_claude_oauth.py
# ==============================================================================

"""
Regression tests verifying removal of spoofed Claude IDE OAuth flows and clean
delegation to official Anthropic API key / Claude CLI authentication.
"""

from __future__ import annotations

import importlib
from unittest.mock import patch

import pytest

from monika.interfaces.cli.commands import auth_ctrl


def test_claude_oauth_spoofing_module_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("monika.infrastructure.auth.claude_oauth")


def test_auth_ctrl_claude_uses_official_api_key_in_vault() -> None:
    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.vault.set_secret") as mock_set,
        patch("monika.interfaces.cli.commands.auth_ctrl.delete_oauth_tokens") as mock_del,
        patch("getpass.getpass", return_value="sk-ant-api03-official-test"),
    ):
        assert auth_ctrl.login_provider("claude") == 0
        mock_set.assert_called_once_with("ANTHROPIC_API_KEY", "sk-ant-api03-official-test", persist_to_os=True)
        mock_del.assert_called_once_with("anthropic")

    assert auth_ctrl.login_provider("claude", no_input=True) == 1
