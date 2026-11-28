"""Hermetic unit tests for OpenCode v2 ACP OS sandbox, CLI discovery, version probe, and process cleanup."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from monika.infrastructure.providers.opencode import acp_sandbox


def test_find_opencode_binary_resolution_variants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Explicit file path pointing to npm .ps1 shim with sibling native opencode.exe
    npm_dir = tmp_path / "npm"
    shim_ps1 = npm_dir / "opencode.ps1"
    native_exe = npm_dir / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
    native_exe.parent.mkdir(parents=True, exist_ok=True)
    shim_ps1.write_text("# shim", encoding="utf-8")
    native_exe.write_text("MZ", encoding="utf-8")

    assert acp_sandbox.find_opencode_binary(str(shim_ps1)) == str(native_exe)

    # 2. Explicit .cmd shim without native exe falls back to shim itself
    cmd_only_dir = tmp_path / "npm_only"
    cmd_only_dir.mkdir(parents=True, exist_ok=True)
    shim_cmd = cmd_only_dir / "opencode.cmd"
    shim_cmd.write_text("@echo off", encoding="utf-8")
    assert acp_sandbox.find_opencode_binary(str(shim_cmd)) == str(shim_cmd)

    # 3. Explicit binary name resolved through shutil.which
    monkeypatch.setattr(acp_sandbox.shutil, "which", lambda name: str(shim_ps1) if name == "custom-oc" else None)
    assert acp_sandbox.find_opencode_binary("custom-oc") == str(native_exe)

    # 4. Explicit non-existent path fails closed (None)
    assert acp_sandbox.find_opencode_binary("does-not-exist-opencode") is None

    # 5. Env OPENCODE_CLI_PATH resolution
    monkeypatch.setenv("OPENCODE_CLI_PATH", str(native_exe))
    assert acp_sandbox.find_opencode_binary() == str(native_exe)
    monkeypatch.delenv("OPENCODE_CLI_PATH", raising=False)

    # 6. Default shutil.which("opencode") found vs missing
    monkeypatch.setattr(acp_sandbox.shutil, "which", lambda name: str(shim_ps1) if name == "opencode" else None)
    assert acp_sandbox.find_opencode_binary() == str(native_exe)

    monkeypatch.setattr(acp_sandbox.shutil, "which", lambda _name: None)
    assert acp_sandbox.find_opencode_binary() is None


def test_probe_opencode_cli_version_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Valid v2.4.2
    monkeypatch.setattr(
        acp_sandbox.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="2.4.2\n", stderr=""),
    )
    assert acp_sandbox.probe_opencode_cli_version("opencode") == (True, "2.4.2")

    # 2. Legacy v1.9.3 fails closed
    monkeypatch.setattr(
        acp_sandbox.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="opencode v1.9.3", stderr=""),
    )
    assert acp_sandbox.probe_opencode_cli_version("opencode") == (False, "opencode v1.9.3")

    # 3. Non-zero exit code
    monkeypatch.setattr(
        acp_sandbox.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=2, stdout="", stderr="bad flag"),
    )
    ok, msg = acp_sandbox.probe_opencode_cli_version("opencode")
    assert ok is False and msg == "exit_2:bad flag"

    # 4. Unparseable version string
    monkeypatch.setattr(
        acp_sandbox.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    assert acp_sandbox.probe_opencode_cli_version("opencode") == (False, "unknown_version")

    # 5. Subprocess exception fails closed
    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise TimeoutError("timed out")

    monkeypatch.setattr(acp_sandbox.subprocess, "run", _boom)
    ok_err, msg_err = acp_sandbox.probe_opencode_cli_version("opencode")
    assert ok_err is False and "probe_failed" in msg_err


def test_build_clean_opencode_env_strips_all_secrets() -> None:
    dirty_env = {
        "PATH": "/usr/bin",
        "TEMP": "/tmp",
        "HTTPS_PROXY": "http://proxy.local:8080",
        "MT5_PASSWORD": "super_secret_mt5_password",
        "GEMINI_API_KEY": "AIza_secret",
        "OPENAI_API_KEY": "sk-secret",
        "ANTHROPIC_API_KEY": "sk-ant-secret",
        "OPENROUTER_API_KEY": "sk-or-secret",
        "TELEGRAM_BOT_TOKEN": "123:secret",
        "DATABASE_URL": "postgresql://user:pass@host/db",
        "OPENCODE_API_KEY": "oc_sk_must_not_leak",
    }

    clean = acp_sandbox.build_clean_opencode_env(source_env=dirty_env)
    assert clean == {
        "PATH": "/usr/bin",
        "TEMP": "/tmp",
        "HTTPS_PROXY": "http://proxy.local:8080",
        "OPENCODE_DB": ":memory:",
    }

    # Explicit api_key and in_memory_db=False
    with_key = acp_sandbox.build_clean_opencode_env(
        in_memory_db=False, api_key=" oc_sk_explicit ", source_env=dirty_env
    )
    assert "OPENCODE_DB" not in with_key
    assert with_key["OPENCODE_API_KEY"] == "oc_sk_explicit"

    # Default os.environ path
    default_env = acp_sandbox.build_clean_opencode_env()
    assert default_env["OPENCODE_DB"] == ":memory:"
    assert "MT5_PASSWORD" not in default_env


def test_write_sandbox_opencode_config_rules(tmp_path: Path) -> None:
    base_cfg_path = acp_sandbox.write_sandbox_opencode_config(tmp_path / "base")
    assert base_cfg_path == tmp_path / "base" / ".opencode" / "opencode.jsonc"
    base_data = json.loads(base_cfg_path.read_text(encoding="utf-8"))
    assert base_data == {
        "permissions": [
            {"action": "*", "resource": "*", "effect": "ask"},
            {"action": "execute", "resource": "*", "effect": "deny"},
        ]
    }

    tool_cfg_path = acp_sandbox.write_sandbox_opencode_config(tmp_path / "turn1", allow_mcp_server_name="monika")
    tool_data = json.loads(tool_cfg_path.read_text(encoding="utf-8"))
    assert tool_data["permissions"][-1] == {"action": "monika_*", "resource": "*", "effect": "allow"}
    assert len(tool_data["permissions"]) == 3


def test_kill_process_tree_windows_and_posix_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Invalid PID is a no-op
    called: list[Any] = []
    monkeypatch.setattr(acp_sandbox.subprocess, "run", lambda *a, **kw: called.append((a, kw)))
    acp_sandbox.kill_process_tree(0)
    acp_sandbox.kill_process_tree(-5)
    assert called == []

    # 2. Windows taskkill success & exception swallowed
    monkeypatch.setattr(acp_sandbox.sys, "platform", "win32")
    acp_sandbox.kill_process_tree(4321)
    assert called and called[0][0][0] == ["taskkill", "/F", "/T", "/PID", "4321"]

    def _run_fail(*_a: Any, **_kw: Any) -> Any:
        raise OSError("taskkill failed")

    monkeypatch.setattr(acp_sandbox.subprocess, "run", _run_fail)
    acp_sandbox.kill_process_tree(4321)

    # 3. POSIX killpg succeeds
    monkeypatch.setattr(acp_sandbox.sys, "platform", "linux")
    killpg_calls: list[tuple[int, int]] = []
    kill_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(acp_sandbox.os, "killpg", lambda pid, sig: killpg_calls.append((pid, sig)), raising=False)
    monkeypatch.setattr(acp_sandbox.os, "kill", lambda pid, sig: kill_calls.append((pid, sig)))
    acp_sandbox.kill_process_tree(999)
    assert len(killpg_calls) == 1 and kill_calls == []

    # 4. POSIX killpg raises OSError -> fallback to os.kill
    def _killpg_err(_pid: int, _sig: int) -> None:
        raise OSError("no pgrp")

    monkeypatch.setattr(acp_sandbox.os, "killpg", _killpg_err, raising=False)
    acp_sandbox.kill_process_tree(999)
    assert len(kill_calls) == 1

    # 5. POSIX without killpg and os.kill raises OSError (swallowed)
    monkeypatch.setattr(acp_sandbox.os, "killpg", None, raising=False)

    def _kill_err(_pid: int, _sig: int) -> None:
        raise OSError("gone")

    monkeypatch.setattr(acp_sandbox.os, "kill", _kill_err)
    acp_sandbox.kill_process_tree(999)
