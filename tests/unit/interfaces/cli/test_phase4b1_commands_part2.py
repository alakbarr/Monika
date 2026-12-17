"""Phase 4B-1 unit tests for auth_ctrl, auth_providers, config_ctrl, config_editor, inspect_ctrl."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from rich.console import Console

import monika.interfaces.cli.commands.auth_ctrl as auth_ctrl_mod
import monika.interfaces.cli.commands.auth_providers as auth_prov_mod
import monika.interfaces.cli.commands.config_ctrl as config_ctrl_mod
import monika.interfaces.cli.commands.config_editor as config_ed_mod
import monika.interfaces.cli.commands.inspect_ctrl as inspect_ctrl_mod
from monika.interfaces.cli.context import cli_main


def test_auth_ctrl_and_providers_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rec_console = Console(width=120, record=True)
    monkeypatch.setattr(auth_ctrl_mod, "console", rec_console)

    class FakeVault:
        def __init__(self) -> None:
            self.data: dict[str, str] = {}

        def get_secret(self, k: str) -> str | None:
            return self.data.get(k)

        def set_secret(self, k: str, v: str, persist_to_os: bool = True) -> None:
            self.data[k] = v

        def delete_secret(self, k: str) -> None:
            self.data.pop(k, None)

    fake_vault = FakeVault()
    monkeypatch.setitem(auth_ctrl_mod.__dict__, "vault", fake_vault)

    # __getattr__ branches
    with pytest.raises(AttributeError):
        auth_ctrl_mod.__getattr__("NO_SUCH_AUTH_ATTR")
    assert auth_ctrl_mod.__getattr__("vault") is fake_vault

    # Delegate wrapper functions via fake auth module
    import contextlib
    from monika.infrastructure.auth.antigravity_profiles import resolve_profile_paths as _real_resolve_paths

    fake_auth = SimpleNamespace(
        APP_DATA_DIR_NAME="antigravity-acp",
        check_antigravity_bridge_health=lambda timeout=0.6: {"running": True, "authenticated": True, "tier": "PRO"},
        clear_isolated_profile_tokens=lambda paths: True,
        clear_oauth_accounts=lambda p: None,
        cross_process_auth_lock=lambda name: contextlib.nullcontext(),
        delete_oauth_tokens=lambda p: None,
        ensure_isolated_profile_dir=lambda spec, paths, **_kw: paths.profile_root,
        exchange_codex_code=lambda r: {"access_token": "tok"},
        find_agy_binary=lambda: "/usr/bin/agy",
        get_antigravity_home=lambda: str(tmp_path),
        get_codex_cli_auth_path=lambda: str(tmp_path / "codex.json"),
        get_oauth_accounts=lambda p: ["acc1"],
        get_oauth_tokens=lambda p: (
            {"api_key": "k", "access_token": "t"} if p in ("zai", "opencode", "codex", "antigravity") else None
        ),
        get_token_expiry_timestamp=lambda r: time.time() + 100_000,
        is_antigravity_installed=lambda: True,
        is_token_expiring=lambda r, fail_closed=True: False,
        poll_codex_authorization=lambda *a, **kw: {"code": "c"},
        prepare_profile_environment=lambda spec, paths, tmp_dir, **_kw: {"PATH": "/bin"},
        probe_agy_cli_auth_status=lambda timeout=8.0, **_kw: {"authenticated": False},
        read_codex_cli_credentials=lambda: None,
        request_codex_device_code=lambda: {"user_code": "U1", "device_auth_id": "D1", "interval": 1},
        resolve_profile_paths=lambda pid, **_kw: _real_resolve_paths(pid, run_dir=tmp_path / "ag_run"),
        save_oauth_tokens=lambda p, d: None,
    )
    from monika.application.services.cli_runtime_service import CliRuntimeService

    monkeypatch.setattr(CliRuntimeService, "get_auth_module", staticmethod(lambda: fake_auth))
    assert auth_ctrl_mod.check_antigravity_bridge_health()["running"] is True
    assert auth_ctrl_mod.find_agy_binary() == "/usr/bin/agy"
    assert auth_ctrl_mod.get_antigravity_home() == str(tmp_path)
    assert auth_ctrl_mod.get_codex_cli_auth_path().endswith("codex.json")
    assert auth_ctrl_mod.get_oauth_accounts("antigravity") == ["acc1"]
    assert auth_ctrl_mod.get_token_expiry_timestamp({}) > 0
    assert auth_ctrl_mod.is_antigravity_installed() is True
    assert auth_ctrl_mod.is_token_expiring({}) is False
    assert auth_ctrl_mod.poll_codex_authorization("d", "u") == {"code": "c"}
    assert auth_ctrl_mod.exchange_codex_code({}) == {"access_token": "tok"}
    assert auth_ctrl_mod.probe_agy_cli_auth_status() == {"authenticated": False}
    assert auth_ctrl_mod.read_codex_cli_credentials() is None
    assert auth_ctrl_mod.request_codex_device_code()["user_code"] == "U1"
    auth_ctrl_mod.save_oauth_tokens("x", {})
    auth_ctrl_mod.clear_oauth_accounts("x")
    auth_ctrl_mod.delete_oauth_tokens("x")

    # _format_expiry branches
    assert "Active" in auth_ctrl_mod._format_expiry(None)
    assert "Expired" in auth_ctrl_mod._format_expiry(time.time() - 10)
    assert "d " in auth_ctrl_mod._format_expiry(time.time() + 100_000)
    assert "h " in auth_ctrl_mod._format_expiry(time.time() + 3600)

    # show_auth_status compact & wide + all provider states
    fake_vault.set_secret("ANTHROPIC_API_KEY", "sk-ant-1")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/claude")
    assert auth_ctrl_mod.handle_auth_command(SimpleNamespace(auth_action="status")) == 0

    compact_console = Console(width=80, record=True)
    monkeypatch.setattr(auth_ctrl_mod, "console", compact_console)
    fake_vault.data.clear()
    fake_auth.check_antigravity_bridge_health = lambda timeout=0.6: {"running": False, "authenticated": False}
    fake_auth.probe_agy_cli_auth_status = lambda timeout=8.0, **_kw: {"authenticated": True, "tier": "ULTRA"}
    fake_auth.get_oauth_tokens = lambda p: {"access_token": "tok"} if p == "codex" else None
    fake_auth.is_token_expiring = lambda r, fail_closed=True: True
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert auth_ctrl_mod.show_auth_status() == 0

    fake_auth.probe_agy_cli_auth_status = lambda timeout=8.0, **_kw: {"authenticated": False}
    fake_auth.read_codex_cli_credentials = lambda: {"access_token": "cli"}
    fake_auth.get_oauth_tokens = lambda p: None
    assert auth_ctrl_mod.show_auth_status() == 0

    fake_auth.is_antigravity_installed = lambda: False
    fake_auth.read_codex_cli_credentials = lambda: None
    assert auth_ctrl_mod.show_auth_status() == 0

    # login_provider & handle_auth_command routing
    monkeypatch.setattr(auth_ctrl_mod, "console", rec_console)
    assert auth_ctrl_mod.handle_auth_command(SimpleNamespace(auth_action="bogus")) == 1
    assert auth_ctrl_mod.login_provider(None) == 1
    assert auth_ctrl_mod.login_provider("gemini") == 1
    assert auth_ctrl_mod.login_provider("unknown_prov") == 1

    # login_claude_agent
    monkeypatch.delenv("OPENCODE_CLAUDE_PATH", raising=False)
    monkeypatch.delenv("CLAUDE_CLI_PATH", raising=False)
    monkeypatch.setattr(auth_prov_mod.shutil, "which", lambda n: None)
    assert auth_ctrl_mod.login_provider("claude_agent") == 1

    monkeypatch.setattr(auth_prov_mod.shutil, "which", lambda n: "/bin/claude")
    monkeypatch.setattr(auth_ctrl_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout=""))
    assert auth_prov_mod.login_claude_agent() == 1

    monkeypatch.setattr(auth_ctrl_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="2.1"))
    monkeypatch.setattr(auth_prov_mod.Path, "home", classmethod(lambda cls: tmp_path))
    assert auth_prov_mod.login_claude_agent() == 1

    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / ".credentials.json").write_text("{}", encoding="utf-8")
    assert auth_prov_mod.login_claude_agent() == 0

    monkeypatch.setattr(auth_ctrl_mod.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(OSError("bad")))
    assert auth_prov_mod.login_claude_agent() == 1

    # login_opencode
    assert (
        auth_ctrl_mod.handle_auth_command(
            SimpleNamespace(auth_action="login", provider="opencode", api_key=None, no_input=True)
        )
        == 1
    )
    monkeypatch.setattr(auth_prov_mod.getpass, "getpass", lambda p: "")
    assert auth_prov_mod.login_opencode() == 1

    class FakeHttpOk:
        status = 200

        def __enter__(self) -> FakeHttpOk:
            return self

        def __exit__(self, *a: object) -> None:
            return None

    monkeypatch.setattr(auth_prov_mod.urllib.request, "urlopen", lambda req, timeout=10: FakeHttpOk())
    assert auth_prov_mod.login_opencode(api_key="oc_sk_123") == 0

    class FakeHttp204(FakeHttpOk):
        status = 204

    monkeypatch.setattr(auth_prov_mod.urllib.request, "urlopen", lambda req, timeout=10: FakeHttp204())
    assert auth_prov_mod.login_opencode(api_key="oc_sk_123") == 0

    monkeypatch.setattr(
        auth_prov_mod.urllib.request,
        "urlopen",
        lambda req, timeout=10: (_ for _ in ()).throw(urllib.error.HTTPError("u", 401, "Unauth", {}, io.BytesIO())),
    )
    assert auth_prov_mod.login_opencode(api_key="oc_sk_123", no_input=True) == 1
    monkeypatch.setattr(auth_prov_mod.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda p: "y")
    assert auth_prov_mod.login_opencode(api_key="oc_sk_123", no_input=False) == 0
    monkeypatch.setattr("builtins.input", lambda p: "n")
    assert auth_prov_mod.login_opencode(api_key="oc_sk_123", no_input=False) == 1

    monkeypatch.setattr(
        auth_prov_mod.urllib.request,
        "urlopen",
        lambda req, timeout=10: (_ for _ in ()).throw(OSError("net down")),
    )
    assert auth_prov_mod.login_opencode(api_key="oc_sk_123", no_input=True) == 1
    monkeypatch.setattr("builtins.input", lambda p: "y")
    assert auth_prov_mod.login_opencode(api_key="oc_sk_123", no_input=False) == 0
    monkeypatch.setattr("builtins.input", lambda p: "n")
    assert auth_prov_mod.login_opencode(api_key="oc_sk_123", no_input=False) == 1

    # login_zai
    monkeypatch.setattr(auth_prov_mod.getpass, "getpass", lambda p: "")
    assert auth_ctrl_mod.login_provider("zai") == 1
    monkeypatch.setattr(auth_prov_mod.getpass, "getpass", lambda p: "zai_key")
    monkeypatch.setattr(auth_prov_mod.urllib.request, "urlopen", lambda req, timeout=10: FakeHttpOk())
    assert auth_prov_mod.login_zai() == 0
    monkeypatch.setattr(auth_prov_mod.urllib.request, "urlopen", lambda req, timeout=10: FakeHttp204())
    assert auth_prov_mod.login_zai() == 0
    monkeypatch.setattr(
        auth_prov_mod.urllib.request,
        "urlopen",
        lambda req, timeout=10: (_ for _ in ()).throw(urllib.error.HTTPError("u", 403, "Forb", {}, io.BytesIO())),
    )
    assert auth_prov_mod.login_zai() == 1
    monkeypatch.setattr(
        auth_prov_mod.urllib.request,
        "urlopen",
        lambda req, timeout=10: (_ for _ in ()).throw(OSError("down")),
    )
    assert auth_prov_mod.login_zai() == 1

    # login_claude
    assert auth_ctrl_mod.login_provider("claude", no_input=True) == 1
    monkeypatch.setattr(auth_prov_mod.getpass, "getpass", lambda p: "")
    assert auth_prov_mod.login_claude() == 1
    assert auth_prov_mod.login_claude(api_key="sk-ant-ok") == 0

    # login_codex
    fake_auth.read_codex_cli_credentials = lambda: {"access_token": "cli"}
    monkeypatch.setattr("builtins.input", lambda p: "y")
    assert auth_ctrl_mod.login_provider("codex") == 0

    monkeypatch.setattr("builtins.input", lambda p: "n")
    fake_auth.request_codex_device_code = lambda: (_ for _ in ()).throw(RuntimeError("req err"))
    assert auth_prov_mod.login_codex() == 1

    fake_auth.read_codex_cli_credentials = lambda: None
    fake_auth.request_codex_device_code = lambda: (_ for _ in ()).throw(RuntimeError("req err"))
    assert auth_prov_mod.login_codex() == 1

    fake_auth.request_codex_device_code = lambda: {"user_code": "", "device_auth_id": ""}
    assert auth_prov_mod.login_codex() == 1

    fake_auth.request_codex_device_code = lambda: {"user_code": "UC", "device_auth_id": "DA", "interval": 1}
    assert auth_prov_mod.login_codex() == 0

    fake_auth.exchange_codex_code = lambda r: {}
    assert auth_prov_mod.login_codex() == 1

    fake_auth.poll_codex_authorization = lambda *a, **kw: (_ for _ in ()).throw(KeyboardInterrupt())
    assert auth_prov_mod.login_codex() == 130

    fake_auth.poll_codex_authorization = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("poll err"))
    assert auth_prov_mod.login_codex() == 1

    # login_antigravity
    fake_auth.find_agy_binary = lambda: None
    assert auth_ctrl_mod.login_provider("antigravity") == 1

    fake_auth.find_agy_binary = lambda: "/bin/agy"
    fake_auth.check_antigravity_bridge_health = lambda timeout=0.6: {
        "running": True,
        "authenticated": True,
        "tier": "PRO",
    }
    assert auth_prov_mod.login_antigravity() == 0

    fake_auth.check_antigravity_bridge_health = lambda timeout=0.6: {"running": False, "authenticated": False}
    fake_auth.probe_agy_cli_auth_status = lambda timeout=8.0, **_kw: {"authenticated": True, "tier": "STD"}
    assert auth_prov_mod.login_antigravity() == 0

    fake_auth.probe_agy_cli_auth_status = lambda timeout=8.0, **_kw: {"authenticated": False}
    assert auth_prov_mod.login_antigravity(no_input=True) == 1

    monkeypatch.setattr(auth_ctrl_mod.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(OSError("no exec")))
    assert auth_prov_mod.login_antigravity(no_input=False) == 1

    monkeypatch.setattr(auth_ctrl_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    assert auth_prov_mod.login_antigravity(no_input=False) == 0

    monkeypatch.setattr(auth_ctrl_mod.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=2))
    assert auth_prov_mod.login_antigravity(no_input=False) == 1

    # logout_provider
    assert auth_ctrl_mod.handle_auth_command(SimpleNamespace(auth_action="logout", provider=None)) == 1
    assert auth_prov_mod.logout_provider("claude_agent") == 0
    assert auth_prov_mod.logout_provider("gemini") == 0
    assert auth_prov_mod.logout_provider("unknown") == 1
    for p in ("antigravity", "zai", "opencode", "claude", "codex"):
        assert auth_prov_mod.logout_provider(p) == 0

    # Multi-profile antigravity status / login / logout branches
    assert auth_prov_mod.login_antigravity(profile="../bad") == 1
    assert auth_prov_mod.logout_provider("antigravity", profile="../bad") == 1
    assert auth_prov_mod.logout_provider("antigravity", profile="acct_b") == 0

    from unittest.mock import patch

    with patch("monika.core.config.settings.load_settings", side_effect=RuntimeError("cfg err")):
        assert auth_ctrl_mod.show_auth_status() == 0
        assert auth_prov_mod.login_antigravity(no_input=True) == 1

    multi_cfg = {
        "llm": {
            "providers": {
                "antigravity": {
                    "profiles": {
                        "default": {"auth_method": "oauth-personal", "enabled": True},
                        "other_p": {"auth_method": "oauth-personal", "enabled": True},
                        "disabled_p": {"auth_method": "oauth-personal", "enabled": False},
                        "paid_p": {
                            "auth_method": "gemini-api-key",
                            "api_key_env": "ANTIGRAVITY_GEMINI_API_KEY",
                            "enabled": True,
                        },
                    }
                }
            }
        }
    }
    other_paths = _real_resolve_paths("other_p", run_dir=tmp_path / "ag_run")
    other_paths.app_data_dir.mkdir(parents=True, exist_ok=True)
    (other_paths.app_data_dir / "antigravity-oauth-token").write_text("{}", encoding="utf-8")

    with patch("monika.core.config.settings.load_settings", return_value=multi_cfg):
        fake_auth.check_antigravity_bridge_health = lambda timeout=0.6: {
            "running": True,
            "authenticated": True,
            "profiles": {"default": {"authenticated": True, "tier": "PRO"}},
        }
        assert auth_ctrl_mod.show_auth_status() == 0
        assert auth_prov_mod.login_antigravity(profile="default") == 0

        fake_auth.check_antigravity_bridge_health = lambda timeout=0.6: {"running": False, "authenticated": False}
        fake_auth.probe_agy_cli_auth_status = lambda timeout=8.0, **_kw: {"authenticated": False, "message": "bad key"}
        assert auth_prov_mod.login_antigravity(profile="paid_p", no_input=True) == 1
        assert auth_prov_mod.login_antigravity(profile="default", no_input=True) == 1


async def test_config_ctrl_and_editor_all_branches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rec_console = Console(width=120, record=True)
    monkeypatch.setattr(cli_main, "get_console", lambda: rec_console, raising=False)
    monkeypatch.setattr(cli_main, "silence_cli_console_logs", lambda: None, raising=False)

    with pytest.raises(AttributeError):
        config_ctrl_mod.__getattr__("NO_SUCH_CFG_ATTR")
    assert config_ctrl_mod.__getattr__("cli_main") is cli_main

    # _mask_config_secrets
    masked = config_ctrl_mod._mask_config_secrets(
        {
            "api_key": "sec",
            "max_tokens": 100,
            "tokens": ["a"],
            "secrets_list": ["s1", {"nested": "v"}],
            "sub": {"db_url": ""},
        }
    )
    assert masked["api_key"] == "********"
    assert masked["max_tokens"] == 100
    assert masked["secrets_list"][0] == "********"

    # _cmd_config_show: API 200, API failure -> local fallback, missing section, json output
    class FakeResp:
        def __init__(self, status: int, body: object, text_val: str = "") -> None:
            self.status = status
            self._body = body
            self._text = text_val

        async def json(self) -> object:
            return self._body

        async def text(self) -> str:
            return self._text

    class FakeSession:
        def __init__(self, get_resp: FakeResp | Exception, put_resp: FakeResp | Exception) -> None:
            self._get_resp = get_resp
            self._put_resp = put_resp

        async def __aenter__(self) -> FakeSession:
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

        async def get(self, url: str) -> FakeResp:
            if isinstance(self._get_resp, Exception):
                raise self._get_resp
            return self._get_resp

        async def put(self, url: str, json: object = None) -> FakeResp:
            if isinstance(self._put_resp, Exception):
                raise self._put_resp
            return self._put_resp

    cfg_data = {
        "paper_trading": {"enabled": True},
        "trading": {"risk": {"risk_percent_per_trade": 1.0}},
        "llm": {"api_key": "secret", "api_keys": {"k1": "v1"}},
    }
    monkeypatch.setattr(
        config_ctrl_mod.aiohttp,
        "ClientSession",
        lambda **kw: FakeSession(FakeResp(200, {"settings": cfg_data}), FakeResp(200, {})),
    )
    assert (
        await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="show", section="trading.risk", json=True)) == 0
    )
    assert "risk_percent_per_trade" in capsys.readouterr().out
    assert (
        await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="show", section="missing.path", json=False))
        == 1
    )

    # Local fallback & API 500 on show
    monkeypatch.setattr(
        config_ctrl_mod.aiohttp,
        "ClientSession",
        lambda **kw: FakeSession(FakeResp(500, {}), FakeResp(200, {})),
    )
    monkeypatch.setattr(cli_main, "load_settings", lambda p=None: cfg_data, raising=False)
    assert await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="show")) == 0

    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text(
        "paper_trading:\n  enabled: true\ntrading:\n  risk:\n    risk_percent_per_trade: 1.0\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        config_ctrl_mod.aiohttp,
        "ClientSession",
        lambda **kw: FakeSession(RuntimeError("offline"), RuntimeError("offline")),
    )
    assert await config_ctrl_mod._cmd_config(SimpleNamespace(config_action=None, config=str(cfg_file))) == 0

    # _cmd_config_set validation & API branches
    assert await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="set", assignments=[])) == 2
    assert await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="set", assignments=["bad_no_eq"])) == 2
    assert await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="set", assignments=["bad..key=1"])) == 2

    # API 200, 422, 403, 500, unexpected exception with custom url
    for status, expected in [(200, 0), (422, 1), (403, 1), (500, 1)]:
        monkeypatch.setattr(
            config_ctrl_mod.aiohttp,
            "ClientSession",
            lambda **kw: FakeSession(FakeResp(200, {}), FakeResp(status, {"message": "err"}, "err")),
        )
        rc = await config_ctrl_mod._cmd_config(
            SimpleNamespace(
                config_action="set",
                assignments=[
                    "trading.risk.b=true",
                    "trading.risk.c=false",
                    "trading.risk.d=null",
                    "trading.risk.e=[1,2]",
                    "trading.risk.f=[bad]",
                    "trading.risk.g=1.5",
                    "trading.risk.h=2",
                    "trading.risk.i=txt",
                ],
            )
        )
        assert rc == expected

    monkeypatch.setattr(
        config_ctrl_mod.aiohttp,
        "ClientSession",
        lambda **kw: FakeSession(FakeResp(200, {}), RuntimeError("bad url")),
    )
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="set", assignments=["trading.risk.b=1"], url="http://custom:9999")
        )
        == 1
    )
    # Generic exception with default URL falls back to local
    import monika.core.config.atomic_writer as aw_mod
    import monika.core.config.settings as settings_mod
    from monika.application.services.cli_runtime_service import CliRuntimeService

    monkeypatch.setattr(settings_mod, "validate_config", lambda c: None)
    monkeypatch.setattr(aw_mod.AtomicConfigWriter, "update_in_place", staticmethod(lambda *a, **kw: None))
    monkeypatch.setattr(
        CliRuntimeService, "log_activity", staticmethod(lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("db")))
    )
    empty_parent = tmp_path / "empty_parent"
    empty_cwd = tmp_path / "empty_cwd"
    empty_parent.mkdir()
    empty_cwd.mkdir()
    monkeypatch.setattr(config_ctrl_mod, "_parent_dir", str(empty_parent))
    monkeypatch.chdir(empty_cwd)
    assert (
        await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="set", assignments=["trading.risk.b=1"])) == 0
    )

    # Relative config/settings.yaml present in cwd
    (empty_cwd / "config").mkdir()
    (empty_cwd / "config" / "settings.yaml").write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    assert (
        await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="set", assignments=["trading.risk.b=1"])) == 0
    )

    # Local fallback set (validate fail, update fail, ok)
    monkeypatch.setattr(
        config_ctrl_mod.aiohttp,
        "ClientSession",
        lambda **kw: FakeSession(FakeResp(200, {}), asyncio.TimeoutError()),
    )
    monkeypatch.setattr(config_ctrl_mod, "_parent_dir", str(tmp_path))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "settings.yaml").write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")

    monkeypatch.setattr(settings_mod, "validate_config", lambda c: (_ for _ in ()).throw(ValueError("bad cfg")))
    assert (
        await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="set", assignments=["trading.risk.b=1"])) == 1
    )

    monkeypatch.setattr(settings_mod, "validate_config", lambda c: None)
    monkeypatch.setattr(
        aw_mod.AtomicConfigWriter,
        "update_in_place",
        staticmethod(lambda *a, **kw: (_ for _ in ()).throw(OSError("io"))),
    )
    assert (
        await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="set", assignments=["trading.risk.b=1"])) == 1
    )

    monkeypatch.setattr(aw_mod.AtomicConfigWriter, "update_in_place", staticmethod(lambda *a, **kw: None))
    monkeypatch.setattr(
        CliRuntimeService, "log_activity", staticmethod(lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("db")))
    )
    assert (
        await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="set", assignments=["trading.risk.b=1"])) == 0
    )

    # _cmd_config_get
    assert await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="get", key="")) == 2
    assert await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="get", key="no.such")) == 1
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="get", key="llm.api_key", raw=True, reveal_secrets=False)
        )
        == 0
    )
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="get", key="llm.api_keys", raw=True, reveal_secrets=False)
        )
        == 0
    )
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="get", key="llm", raw=True, reveal_secrets=True)
        )
        == 0
    )
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="get", key="llm", raw=False, reveal_secrets=False)
        )
        == 0
    )
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(
                config_action="get", key="trading.risk.risk_percent_per_trade", raw=False, reveal_secrets=False
            )
        )
        == 0
    )
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="get", key="trading", raw=False, reveal_secrets=False)
        )
        == 0
    )

    # _cmd_config_unset
    assert await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="unset", key="")) == 2
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="unset", key="x", config=str(tmp_path / "missing.yaml"))
        )
        == 1
    )
    unset_cfg = tmp_path / "unset.yaml"
    unset_cfg.write_text("trading:\n  risk:\n    x: 1\n", encoding="utf-8")
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="unset", key="missing.a.b", config=str(unset_cfg))
        )
        == 1
    )
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="unset", key="trading.risk.missing", config=str(unset_cfg))
        )
        == 1
    )

    monkeypatch.setattr(aw_mod.AtomicConfigWriter, "write", staticmethod(lambda *a, **kw: None))
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="unset", key="trading.risk.x", config=str(unset_cfg))
        )
        == 0
    )

    # merged_check missing intermediate / leaf keys
    unset_cfg.write_text("trading:\n  risk:\n    x: 1\n", encoding="utf-8")
    monkeypatch.setattr(cli_main, "load_settings", lambda p=None: {}, raising=False)
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="unset", key="trading.risk.x", config=str(unset_cfg))
        )
        == 0
    )

    unset_cfg.write_text("trading:\n  risk:\n    x: 1\n", encoding="utf-8")
    monkeypatch.setattr(cli_main, "load_settings", lambda p=None: {"trading": {"risk": {"x": 1}}}, raising=False)
    monkeypatch.setattr(
        aw_mod.AtomicConfigWriter, "write", staticmethod(lambda *a, **kw: (_ for _ in ()).throw(OSError("w fail")))
    )
    assert (
        await config_ctrl_mod._cmd_config(
            SimpleNamespace(config_action="unset", key="trading.risk.x", config=str(unset_cfg))
        )
        == 1
    )

    # _cmd_onboarding
    import monika.interfaces.cli.onboarding_trader as onb_mod

    monkeypatch.setattr(onb_mod, "TraderOnboarding", lambda: SimpleNamespace(run_interview=lambda: None))
    assert await config_ctrl_mod._cmd_onboarding(SimpleNamespace()) == 0

    # _cmd_config_edit
    monkeypatch.setattr(config_ed_mod, "_parent_dir", str(tmp_path))
    assert await config_ctrl_mod._cmd_config(SimpleNamespace(config_action="edit", plugin_id="bad/id!")) == 2

    orig_rel_to = Path.is_relative_to
    monkeypatch.setattr(Path, "is_relative_to", lambda self, other: False)
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id="my_plugin")) == 2
    monkeypatch.setattr(Path, "is_relative_to", orig_rel_to)

    monkeypatch.setenv("EDITOR", "nano;rm -rf /")
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id="my_plugin")) == 2

    monkeypatch.setenv("EDITOR", "   ")
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id="my_plugin")) == 2

    monkeypatch.setenv("EDITOR", "missing_editor_bin_xyz")
    monkeypatch.setattr(config_ed_mod.shutil, "which", lambda cmd: None)
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id="my_plugin")) == 2

    monkeypatch.setenv("EDITOR", "python")
    monkeypatch.setattr(config_ed_mod.shutil, "which", lambda cmd: "/usr/bin/python")
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id="my_plugin")) == 2

    monkeypatch.setenv("EDITOR", "nano")
    monkeypatch.setattr(config_ed_mod.shutil, "which", lambda cmd: "/usr/bin/nano")
    monkeypatch.setattr(config_ed_mod.subprocess, "run", lambda cmd: SimpleNamespace(returncode=2))
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id="my_plugin")) == 2

    monkeypatch.setattr(config_ed_mod.subprocess, "run", lambda cmd: SimpleNamespace(returncode=0))
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id="my_plugin")) == 0

    plugin_yaml = tmp_path / "config" / "plugins" / "my_plugin.yaml"
    plugin_yaml.write_text(":\n  - [bad yaml", encoding="utf-8")
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id="my_plugin")) == 1

    # settings.yaml edit ok + validation fail + backup restore + exception
    edit_cfg = tmp_path / "edit.yaml"
    edit_cfg.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    bak_cfg = tmp_path / "edit.yaml.bak"
    bak_cfg.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setattr(aw_mod.AtomicConfigWriter, "backup", staticmethod(lambda p: bak_cfg))
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id=None, config=str(edit_cfg))) == 0

    monkeypatch.setattr(settings_mod, "validate_config", lambda c: (_ for _ in ()).throw(ValueError("bad")))
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id=None, config=str(edit_cfg))) == 1

    monkeypatch.setattr(
        aw_mod.AtomicConfigWriter, "backup", staticmethod(lambda p: (_ for _ in ()).throw(OSError("bak")))
    )
    monkeypatch.setattr(settings_mod, "validate_config", lambda c: (_ for _ in ()).throw(ValueError("bad")))
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id=None, config=str(edit_cfg))) == 1
    assert (
        await config_ed_mod._cmd_config_edit(
            SimpleNamespace(plugin_id=None, config=str(tmp_path / "nonexistent_edit.yaml"))
        )
        == 1
    )

    monkeypatch.setattr(config_ed_mod.subprocess, "run", lambda cmd: (_ for _ in ()).throw(OSError("spawn")))
    assert await config_ed_mod._cmd_config_edit(SimpleNamespace(plugin_id=None, config=str(edit_cfg))) == 1


async def test_inspect_ctrl_all_branches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rec_console = Console(width=120, record=True)
    monkeypatch.setattr(cli_main, "get_console", lambda: rec_console, raising=False)
    monkeypatch.setattr(cli_main, "silence_cli_console_logs", lambda: None, raising=False)

    with pytest.raises(AttributeError):
        inspect_ctrl_mod.__getattr__("NO_SUCH_INSP_ATTR")
    assert inspect_ctrl_mod.__getattr__("cli_main") is cli_main

    from monika.application.services.cli_runtime_service import CliRuntimeService
    from monika.application.services.log_stream_service import LogStreamService

    # _cmd_sessions: API 200, API error -> local empty, local populated
    class FakeResp:
        def __init__(self, status: int = 200) -> None:
            self.status = status

        async def json(self) -> list[dict[str, object]]:
            return [
                {
                    "session_id": "s1",
                    "source": "dashboard",
                    "message_count": 3,
                    "last_active": "2026-01-01T00:00:00",
                    "last_message": "hi",
                },
                {
                    "session_id": "s2",
                    "source": "cli",
                    "message_count": 1,
                    "last_active": "2026-01-01T00:00:00",
                    "last_message": "ok",
                },
                {
                    "session_id": "s3",
                    "source": "telegram",
                    "message_count": 2,
                    "last_active": "2026-01-01T00:00:00",
                    "last_message": "yo",
                },
            ]

    class FakeHttpSess:
        def __init__(self, fail: bool = False, status: int = 200) -> None:
            self.fail = fail
            self.status = status

        async def __aenter__(self) -> FakeHttpSess:
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

        async def get(self, url: str) -> FakeResp:
            if self.fail:
                raise RuntimeError("offline")
            return FakeResp(self.status)

    monkeypatch.setattr(inspect_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(fail=False))
    await inspect_ctrl_mod._cmd_sessions(SimpleNamespace(source="cli", limit=10))

    async def empty_sessions(**kw: object) -> list[dict[str, object]]:
        return []

    monkeypatch.setattr(inspect_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(fail=False, status=500))
    monkeypatch.setattr(CliRuntimeService, "get_cli_sessions", staticmethod(empty_sessions))
    await inspect_ctrl_mod._cmd_sessions(SimpleNamespace(source="all", limit=10))

    monkeypatch.setattr(inspect_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(fail=True))
    await inspect_ctrl_mod._cmd_sessions(SimpleNamespace(source="all", limit=10))

    # _cmd_logs: source=file (security error, snapshot + no follow, snapshot + follow KeyboardInterrupt)
    async def bad_read(**kw: object) -> dict[str, object]:
        raise PermissionError("denied")

    monkeypatch.setattr(LogStreamService, "read_recent_lines", staticmethod(bad_read))
    await inspect_ctrl_mod._cmd_logs(SimpleNamespace(source="file", file="../secret.log"))

    async def ok_read(**kw: object) -> dict[str, object]:
        return {"lines": ["plain_not_dict", {"level": "INFO", "line": "hello"}]}

    async def none_read(**kw: object) -> dict[str, object]:
        return {"lines": None}

    class FakeStreamer:
        def __init__(self) -> None:
            self.stopped = False

        async def tail(self, poll_interval_seconds: float = 0.5):
            yield "tail line"
            raise KeyboardInterrupt()

        def stop(self) -> None:
            self.stopped = True

    st = FakeStreamer()
    monkeypatch.setattr(LogStreamService, "read_recent_lines", staticmethod(none_read))
    await inspect_ctrl_mod._cmd_logs(SimpleNamespace(source="file", follow=False))
    monkeypatch.setattr(LogStreamService, "read_recent_lines", staticmethod(ok_read))
    monkeypatch.setattr(LogStreamService, "create_streamer", staticmethod(lambda **kw: st))
    await inspect_ctrl_mod._cmd_logs(SimpleNamespace(source="file", follow=False))
    await inspect_ctrl_mod._cmd_logs(SimpleNamespace(source="file", follow=True))
    assert st.stopped is True

    # _cmd_logs: source=db (no follow, follow with KeyboardInterrupt)
    db_calls = {"n": 0}

    async def fake_cli_logs(**kw: object) -> list[dict[str, object]]:
        db_calls["n"] += 1
        if db_calls["n"] == 1:
            return [
                {"id": 1, "timestamp": "2026-01-01T10:00:00", "category": "error", "actor": "a", "description": "e"},
                {"id": 2, "timestamp": "2026-01-01T10:00:01", "category": "risk", "actor": "a", "description": "r"},
                {"id": 3, "timestamp": "2026-01-01T10:00:02", "category": "trade", "actor": "a", "description": "t"},
                {
                    "id": 4,
                    "timestamp": "2026-01-01T10:00:03",
                    "category": "analysis",
                    "actor": "a",
                    "description": "an",
                },
                {"id": 5, "timestamp": "plain", "category": "other", "actor": "a", "description": "o"},
            ]
        return [{"id": 6, "timestamp": "t", "category": "system", "actor": "a", "description": "follow"}]

    monkeypatch.setattr(CliRuntimeService, "get_cli_logs", staticmethod(fake_cli_logs))
    await inspect_ctrl_mod._cmd_logs(SimpleNamespace(source="db", follow=False))

    sleep_calls = {"n": 0}

    async def fake_sleep(s: float) -> None:
        sleep_calls["n"] += 1
        if sleep_calls["n"] >= 2:
            raise KeyboardInterrupt()

    monkeypatch.setattr(inspect_ctrl_mod.asyncio, "sleep", fake_sleep)
    await inspect_ctrl_mod._cmd_logs(SimpleNamespace(source="db", follow=True))

    # _cmd_doctor
    import monika.interfaces.cli.doctor as doc_mod

    class FakeDoc:
        def __init__(self, **kw: object) -> None:
            return None

        async def run_diagnostics(self) -> None:
            return None

        def render_report(self, json_output: bool = False) -> int:
            return 0

    monkeypatch.setattr(doc_mod, "CliSystemDoctor", FakeDoc)
    assert await inspect_ctrl_mod._cmd_doctor(SimpleNamespace(offline=True)) == 0

    # _cmd_setup
    import monika.interfaces.cli.wizard.runner as sw_mod

    monkeypatch.setattr(sw_mod, "SetupWizard", lambda settings_path=None: SimpleNamespace(run_wizard=lambda **kw: True))
    assert await inspect_ctrl_mod._cmd_setup(SimpleNamespace()) == 0

    # _cmd_profile all actions + error paths
    monkeypatch.setattr("monika.core.paths.get_profiles_dir", lambda: tmp_path / "profiles")
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: tmp_path)
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "settings.yaml").write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")

    capsys.readouterr()
    assert await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="list", json=True)) == 0
    assert json.loads(capsys.readouterr().out)[0]["name"] == "default"
    assert await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="list", json=False)) == 0

    assert await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="create", name="p1")) == 0
    assert await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="create", name="p1")) == 1

    assert await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="use", name="p1")) == 0
    assert await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="use", name="missing")) == 1

    zip_p = tmp_path / "p1.zip"
    assert (
        await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="export", name="p1", zip_path=str(zip_p)))
        == 0
    )
    assert (
        await inspect_ctrl_mod._cmd_profile(
            SimpleNamespace(profile_action="export", name="missing", zip_path=str(zip_p))
        )
        == 1
    )

    assert (
        await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="import", zip_path=str(zip_p), name="p2"))
        == 0
    )
    assert (
        await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="import", zip_path=str(zip_p), name="p2"))
        == 1
    )

    assert await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="delete", name="p1")) == 0
    assert await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="delete", name="p1")) == 1
    assert await inspect_ctrl_mod._cmd_profile(SimpleNamespace(profile_action="bogus")) == 2
