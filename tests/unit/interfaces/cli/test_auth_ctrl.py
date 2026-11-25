# ==============================================================================
# File: tests/cli/test_auth_ctrl.py
# ==============================================================================

"""
Unit tests for CLI Authentication Controller (ACP-based Antigravity & Subscription providers).
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from monika.interfaces.cli.commands.auth_ctrl import (
    handle_auth_command,
    login_provider,
    logout_provider,
    show_auth_status,
)


def test_show_auth_status_runs_cleanly_offline_unauthenticated():
    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts", return_value=[]),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value=None),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.check_antigravity_bridge_health",
            return_value={"running": False, "authenticated": False, "message": "Bridge offline"},
        ),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.probe_agy_cli_auth_status",
            return_value={"installed": True, "authenticated": False, "tier": None, "message": "unauthenticated"},
        ),
        patch("monika.interfaces.cli.commands.auth_ctrl.is_antigravity_installed", return_value=True),
        patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=Path(r"C:\bin\agy.exe")),
    ):
        assert show_auth_status() == 0


def test_show_auth_status_bridge_idle_but_cli_authenticated():
    captured_rows: list[tuple[str, ...]] = []

    class _RecordingConsole:
        def print(self, obj, *args, **kwargs):
            if hasattr(obj, "rows") and hasattr(obj, "columns"):
                for r in range(len(obj.rows)):
                    captured_rows.append(tuple(str(col._cells[r]) for col in obj.columns))

    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.console", _RecordingConsole()),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts", return_value=[]),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value=None),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.check_antigravity_bridge_health",
            return_value={"running": False, "authenticated": False, "message": "Bridge offline"},
        ),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.probe_agy_cli_auth_status",
            return_value={
                "installed": True,
                "authenticated": True,
                "tier": "Google AI Pro",
                "agy_path": r"C:\bin\agy.exe",
                "message": "OK",
            },
        ),
        patch("monika.interfaces.cli.commands.auth_ctrl.is_antigravity_installed", return_value=True),
        patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=Path(r"C:\bin\agy.exe")),
    ):
        assert show_auth_status() == 0

    agy_row = next(r for r in captured_rows if r[0] == "Antigravity")
    assert "AUTHENTICATED (Google AI Pro)" in agy_row[2]
    assert "READY TO LOGIN" not in agy_row[2]
    assert "Bridge idle" in agy_row[4]


def test_show_auth_status_with_online_acp_and_legacy_warning():
    with (
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts",
            side_effect=lambda p: [{"email": "old@example.com"}] if p == "antigravity" else [],
        ),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value=None),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.check_antigravity_bridge_health",
            return_value={
                "running": True,
                "authenticated": True,
                "healthy": True,
                "tier": "Google AI Pro",
                "proxy_url": "http://127.0.0.1:8877/v1",
            },
        ),
        patch("monika.interfaces.cli.commands.auth_ctrl.is_antigravity_installed", return_value=True),
        patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=Path(r"C:\bin\agy.exe")),
    ):
        assert show_auth_status() == 0


def test_handle_auth_command_status():
    args = SimpleNamespace(auth_action="status")
    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts", return_value=[]),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value=None),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.check_antigravity_bridge_health",
            return_value={"running": False, "authenticated": False, "message": "Bridge offline"},
        ),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.probe_agy_cli_auth_status",
            return_value={"installed": True, "authenticated": False, "tier": None, "message": "unauthenticated"},
        ),
        patch("monika.interfaces.cli.commands.auth_ctrl.is_antigravity_installed", return_value=True),
        patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=Path(r"C:\bin\agy.exe")),
    ):
        assert handle_auth_command(args) == 0


def test_handle_auth_command_login_invalid():
    args = SimpleNamespace(auth_action="login", provider="invalid_prov", no_input=True)
    assert handle_auth_command(args) == 1


def test_login_antigravity_purges_legacy_and_runs_official_cli():
    fake_agy = Path(r"C:\bin\agy.exe")
    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts", return_value=[{"email": "old"}]),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value={"access_token": "ya29.old"}),
        patch("monika.interfaces.cli.commands.auth_ctrl.clear_oauth_accounts") as mock_clear_acc,
        patch("monika.interfaces.cli.commands.auth_ctrl.delete_oauth_tokens") as mock_del_tok,
        patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=fake_agy),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.check_antigravity_bridge_health",
            return_value={"running": False, "authenticated": False, "healthy": False},
        ),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.probe_agy_cli_auth_status",
            return_value={"installed": True, "authenticated": False, "tier": None, "message": "unauthenticated"},
        ),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.subprocess.run",
            return_value=SimpleNamespace(returncode=0),
        ) as mock_run,
    ):
        assert login_provider("antigravity") == 0
        mock_clear_acc.assert_called_once_with("antigravity")
        mock_del_tok.assert_called_once_with("antigravity")
        agy_calls = [
            call
            for call in mock_run.call_args_list
            if call.args and call.args[0] and str(fake_agy) == str(call.args[0][0])
        ]
        assert len(agy_calls) == 1
        cmd_arg = agy_calls[0].args[0]
        assert cmd_arg[:2] == [str(fake_agy), "acp"]
        assert "--gemini-dir" in cmd_arg
        assert "--login" in cmd_arg
        assert agy_calls[0].kwargs["check"] is False
        run_env = agy_calls[0].kwargs["env"]
        assert run_env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
        assert "GEMINI_HOME" in run_env


def test_login_antigravity_no_input_and_missing_binary():
    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts", return_value=[]),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value=None),
        patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=None),
    ):
        assert login_provider("antigravity") == 1

    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts", return_value=[]),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value=None),
        patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=Path(r"C:\bin\agy.exe")),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.check_antigravity_bridge_health",
            return_value={"running": True, "authenticated": True, "healthy": True, "tier": "Google AI Pro"},
        ),
    ):
        assert login_provider("agy", no_input=True) == 0

    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts", return_value=[]),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value=None),
        patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=Path(r"C:\bin\agy.exe")),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.check_antigravity_bridge_health",
            return_value={"running": False, "authenticated": False, "healthy": False},
        ),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.probe_agy_cli_auth_status",
            return_value={"installed": True, "authenticated": True, "tier": "Google AI Pro", "message": "OK"},
        ),
        patch("monika.interfaces.cli.commands.auth_ctrl.subprocess.run") as mock_run,
    ):
        assert login_provider("antigravity", no_input=True) == 0
        mock_run.assert_not_called()

    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts", return_value=[]),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value=None),
        patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=Path(r"C:\bin\agy.exe")),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.check_antigravity_bridge_health",
            return_value={"running": False, "authenticated": False, "healthy": False},
        ),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.probe_agy_cli_auth_status",
            return_value={"installed": True, "authenticated": False, "tier": None, "message": "unauthenticated"},
        ),
    ):
        assert login_provider("antigravity", no_input=True) == 1


def test_login_and_logout_gemini_unlinked_from_antigravity():
    assert login_provider("gemini") == 1
    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.clear_oauth_accounts") as mock_clear,
        patch("monika.interfaces.cli.commands.auth_ctrl.delete_oauth_tokens") as mock_delete,
    ):
        assert logout_provider("gemini") == 0
        mock_clear.assert_not_called()
        mock_delete.assert_not_called()


def test_logout_provider_antigravity_and_agy_purge_legacy_vault():
    for alias in ("antigravity", "agy"):
        with (
            patch("monika.interfaces.cli.commands.auth_ctrl.clear_oauth_accounts") as mock_clear,
            patch("monika.interfaces.cli.commands.auth_ctrl.delete_oauth_tokens") as mock_delete,
        ):
            assert logout_provider(alias) == 0
            mock_clear.assert_called_once_with("antigravity")
            mock_delete.assert_called_once_with("antigravity")


def test_logout_provider_zai_opencode_and_invalid():
    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.delete_oauth_tokens") as mock_delete,
        patch("monika.interfaces.cli.commands.auth_ctrl.vault.delete_secret") as mock_vault_del,
    ):
        assert logout_provider("zai") == 0
        mock_delete.assert_called_once_with("zai")
        mock_vault_del.assert_called_once_with("ZAI_API_KEY")

    with (
        patch("monika.interfaces.cli.commands.auth_ctrl.delete_oauth_tokens") as mock_delete,
        patch("monika.interfaces.cli.commands.auth_ctrl.vault.delete_secret") as mock_vault_del,
    ):
        assert logout_provider("opencode") == 0
        mock_delete.assert_called_once_with("opencode")
        mock_vault_del.assert_called_once_with("OPENCODE_API_KEY")

    assert logout_provider("unknown_prov") == 1


def test_show_auth_status_with_opencode():
    with (
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.vault.get_secret",
            side_effect=lambda k: "oc_sk_test" if k == "OPENCODE_API_KEY" else None,
        ),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_accounts", return_value=[]),
        patch("monika.interfaces.cli.commands.auth_ctrl.get_oauth_tokens", return_value=None),
        patch(
            "monika.interfaces.cli.commands.auth_ctrl.check_antigravity_bridge_health",
            return_value={"running": False},
        ),
        patch("monika.interfaces.cli.commands.auth_ctrl.is_antigravity_installed", return_value=False),
        patch("monika.interfaces.cli.commands.auth_ctrl.find_agy_binary", return_value=None),
    ):
        assert show_auth_status() == 0


def test_login_opencode_success():
    from unittest.mock import MagicMock

    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.__enter__.return_value = mock_resp

    with (
        patch("getpass.getpass", return_value="oc_sk_123456"),
        patch("urllib.request.urlopen", return_value=mock_resp),
        patch("monika.interfaces.cli.commands.auth_ctrl.vault.set_secret") as mock_set,
        patch("monika.interfaces.cli.commands.auth_ctrl.save_oauth_tokens") as mock_save,
    ):
        assert login_provider("opencode") == 0
        mock_set.assert_called_once_with("OPENCODE_API_KEY", "oc_sk_123456", persist_to_os=True)
        mock_save.assert_called_once()
