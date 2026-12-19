# ==============================================================================
# File: tests/auth/test_antigravity_bridge.py
# ==============================================================================

"""
Comprehensive tests for the hardened official Antigravity ACP Bridge (`antigravity_bridge.py`
and `monika.infrastructure.auth.acp_server`).
"""

from __future__ import annotations

import base64
import contextlib
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
from typing import Any
from unittest.mock import MagicMock, patch
import urllib.error
import urllib.request

import pytest

import monika.infrastructure.auth.antigravity_bridge_launcher as ag_launcher
import monika.infrastructure.auth.acp_server as bridge_srv
import monika.infrastructure.auth.antigravity_bridge as ag_auth


class _FakePipeProc:
    """In-process OS-pipe-backed mock subprocess talking real ACP JSON-RPC 2.0 over stdio."""

    def __init__(self, handler_fn):
        self.pid = 99999
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        err_r, err_w = os.pipe()

        self.stdin = os.fdopen(in_w, "w", encoding="utf-8", buffering=1)
        self.stdout = os.fdopen(out_r, "r", encoding="utf-8", buffering=1)
        self.stderr = os.fdopen(err_r, "r", encoding="utf-8", buffering=1)

        self._child_in = os.fdopen(in_r, "r", encoding="utf-8", buffering=1)
        self._child_out = os.fdopen(out_w, "w", encoding="utf-8", buffering=1)
        self._child_err = os.fdopen(err_w, "w", encoding="utf-8", buffering=1)
        self._returncode: int | None = None
        self.permission_responses: list[dict[str, Any]] = []
        self.recorded_requests: list[dict[str, Any]] = []

        self._thread = threading.Thread(
            target=lambda: handler_fn(self),
            daemon=True,
        )
        self._thread.start()

    def poll(self) -> int | None:
        return self._returncode

    def wait(self, timeout: float | None = None) -> int:
        self._returncode = 0
        self.close_pipes()
        return 0

    def send_out(self, payload: dict[str, Any]) -> None:
        self._child_out.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._child_out.flush()

    def close_pipes(self) -> None:
        for stream in (self._child_out, self._child_err, self._child_in):
            with contextlib.suppress(OSError, ValueError):
                stream.close()


def _make_acp_popen(fake_proc: _FakePipeProc, recorded_cmds: list[list[str]] | None = None):
    """Return fake ACP subprocess for `agy acp` and a harmless stub for `taskkill` cleanup calls."""

    class _NoopCleanupProc:
        returncode = 0

        def __init__(self, args: list[str]) -> None:
            self.args = args

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def communicate(self, *args, **kwargs):
            return ("", "")

        def poll(self):
            return 0

    def _popen(cmd, *a, **kw):
        cmd_list = [str(part) for part in cmd]
        if cmd_list and "taskkill" in cmd_list[0].lower():
            return _NoopCleanupProc(cmd_list)
        if recorded_cmds is not None:
            recorded_cmds.append(cmd_list)
        return fake_proc

    return _popen


def test_find_agy_binary_discovery_order(tmp_path: Path):
    fake_cli = tmp_path / ("agy.exe" if os.name == "nt" else "agy")
    fake_cli.write_text("binary", encoding="utf-8")

    with patch.dict("os.environ", {"ANTIGRAVITY_CLI_PATH": str(fake_cli)}, clear=True):
        assert ag_auth.find_agy_binary() == fake_cli
        assert ag_auth.is_antigravity_installed() is True

    with (
        patch.dict("os.environ", {}, clear=True),
        patch("monika.infrastructure.auth.antigravity_bridge.shutil.which", return_value=str(fake_cli)),
    ):
        assert ag_auth.find_agy_binary() == fake_cli

    with (
        patch.dict("os.environ", {"ANTIGRAVITY_CLI_PATH": str(tmp_path / "missing.exe")}, clear=True),
        patch("monika.infrastructure.auth.antigravity_bridge.shutil.which", return_value=None),
        patch("pathlib.Path.is_file", return_value=False),
    ):
        assert ag_auth.find_agy_binary() is None
        assert ag_auth.is_antigravity_installed() is False


def test_is_antigravity_needed_in_settings_branches():
    assert ag_auth.is_antigravity_needed_in_settings(None) is False
    assert ag_auth.is_antigravity_needed_in_settings({}) is False

    assert (
        ag_auth.is_antigravity_needed_in_settings(
            {
                "llm": {
                    "providers": {"antigravity": {"enabled": False}},
                    "task_roles": {"stage1": {"provider": "antigravity"}},
                }
            }
        )
        is False
    )
    assert ag_auth.is_antigravity_needed_in_settings({"llm": {"providers": {"antigravity": {"enabled": True}}}}) is True
    assert (
        ag_auth.is_antigravity_needed_in_settings(
            {"llm": {"task_roles": {"judge": {"provider": {"primary": "openrouter", "fallback_1": "agy"}}}}}
        )
        is True
    )
    assert (
        ag_auth.is_antigravity_needed_in_settings(
            {"llm": {"task_roles": {"judge": {"primary": "antigravity:gemini-4-hydrogen-xhigh"}}}}
        )
        is True
    )


def test_check_antigravity_bridge_health_version_and_url_normalization():
    captured_urls: list[str] = []

    def _fake_urlopen(req, timeout=3.0):
        captured_urls.append(req.full_url)
        cm = MagicMock()
        body = json.dumps(
            {
                "status": "healthy",
                "healthy": True,
                "authenticated": True,
                "tier": "Google AI Pro",
                "version": ag_auth.BRIDGE_PROTOCOL_VERSION,
                "transport": "acp",
            }
        ).encode("utf-8")
        cm.__enter__.return_value = MagicMock(status=200, read=MagicMock(return_value=body))
        return cm

    with patch("monika.infrastructure.auth.antigravity_bridge.urllib.request.urlopen", side_effect=_fake_urlopen):
        res1 = ag_auth.check_antigravity_bridge_health("http://127.0.0.1:8877/v1")
        res2 = ag_auth.check_antigravity_bridge_health("http://127.0.0.1:8877")
        assert captured_urls == ["http://127.0.0.1:8877/v1/health", "http://127.0.0.1:8877/v1/health"]
        assert res1["healthy"] is True
        assert res1["authenticated"] is True
        assert res1["tier"] == "Google AI Pro"
        assert res2["healthy"] is True

    # Stale bridge protocol version fails health check safely
    def _stale_urlopen(req, timeout=3.0):
        cm = MagicMock()
        body = json.dumps({"status": "ok", "healthy": True, "authenticated": True, "version": "1.0.0"}).encode("utf-8")
        cm.__enter__.return_value = MagicMock(status=200, read=MagicMock(return_value=body))
        return cm

    with patch("monika.infrastructure.auth.antigravity_bridge.urllib.request.urlopen", side_effect=_stale_urlopen):
        res_stale = ag_auth.check_antigravity_bridge_health("http://127.0.0.1:8877/v1")
        assert res_stale["running"] is True
        assert res_stale["healthy"] is False


def test_ensure_antigravity_bridge_running_stale_pid_and_spawn(tmp_path: Path):
    sandbox_dir = tmp_path / "sandbox"
    sandbox_dir.mkdir(parents=True)
    (sandbox_dir / ".bridge.pid").write_text("44444", encoding="utf-8")

    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("cli", encoding="utf-8")

    health_sequence = iter(
        [
            {"running": False, "healthy": False},
            {"running": True, "healthy": False, "version": "1.0.0", "transport": None, "authenticated": False},
            {
                "running": True,
                "healthy": True,
                "version": ag_auth.BRIDGE_PROTOCOL_VERSION,
                "transport": "acp",
                "authenticated": True,
                "tier": "Google AI Pro",
            },
        ]
    )

    (sandbox_dir / ".bridge.pid").write_text("424242", encoding="utf-8")
    mock_ps_proc = MagicMock()
    mock_ps_proc.cmdline.return_value = ["python", "-m", "monika.infrastructure.auth.acp_server"]

    with (
        patch("monika.infrastructure.auth.antigravity_bridge.get_antigravity_sandbox_dir", return_value=sandbox_dir),
        patch("monika.infrastructure.auth.antigravity_bridge.find_agy_binary", return_value=fake_agy),
        patch(
            "monika.infrastructure.auth.antigravity_bridge.check_antigravity_bridge_health",
            side_effect=lambda *a, **kw: next(health_sequence),
        ),
        patch("psutil.Process", return_value=mock_ps_proc),
        patch("monika.infrastructure.auth.antigravity_bridge.terminate_pid_tree", return_value=True) as mock_kill,
        patch("monika.infrastructure.auth.antigravity_bridge.subprocess.Popen") as mock_popen,
        patch("monika.infrastructure.auth.antigravity_bridge.time.sleep"),
    ):
        assert ag_launcher.ensure_antigravity_bridge_running("http://127.0.0.1:8899/v1", wait_seconds=2.0) is True
        mock_kill.assert_called_once_with(424242, kill_process_group=False)
        assert mock_popen.called
        spawn_cmd = mock_popen.call_args.args[0]
        assert "--parent-pid" in spawn_cmd
        assert spawn_cmd[spawn_cmd.index("--parent-pid") + 1].isdigit()
        if os.name == "nt":
            flags = mock_popen.call_args.kwargs["creationflags"]
            assert flags & 0x08000000
            assert flags & 0x00000200
            assert not (flags & 0x00000008)
        spawn_env = mock_popen.call_args.kwargs["env"]
        assert spawn_env["ANTIGRAVITY_PORT"] == "8899"
        assert spawn_env["ANTIGRAVITY_CLI_PATH"] == str(fake_agy)

    with patch.dict(
        "os.environ",
        {
            "ANTIGRAVITY_ACP_CLIENT_NAME": "custom-acp",
            "ANTIGRAVITY_MAX_REQUESTS_PER_HOUR": "25",
            "ANTIGRAVITY_TIMEOUT": "600",
            "ANTIGRAVITY_MAX_WORKER_REQUESTS": "250",
            "MT5_PASSWORD": "must-not-leak",
        },
        clear=True,
    ):
        forwarded_env = ag_auth._build_bridge_process_env(8877, fake_agy)
        assert forwarded_env["ANTIGRAVITY_ACP_CLIENT_NAME"] == "custom-acp"
        assert forwarded_env["ANTIGRAVITY_MAX_REQUESTS_PER_HOUR"] == "25"
        assert forwarded_env["ANTIGRAVITY_TIMEOUT"] == "600"
        assert forwarded_env["ANTIGRAVITY_MAX_WORKER_REQUESTS"] == "250"
        assert "MT5_PASSWORD" not in forwarded_env


def test_probe_agy_cli_auth_status_acp_handshake(tmp_path: Path):
    from monika.infrastructure.auth.antigravity_profiles import resolve_profile_paths

    iso_paths = resolve_profile_paths("default")
    gem_dir = iso_paths.profile_root
    sbx_dir = iso_paths.sandbox_dir
    sbx_dir.mkdir(parents=True, exist_ok=True)
    (sbx_dir / "AGENTS.md").write_text("stale", encoding="utf-8")
    (sbx_dir / "GEMINI.md").write_text("stale", encoding="utf-8")
    spawned_cmds: list[list[str]] = []

    def _mock_probe_child(proc: _FakePipeProc) -> None:
        while True:
            line = proc._child_in.readline()
            if not line:
                break
            req = json.loads(line)
            proc.recorded_requests.append(req)
            method = req.get("method")
            rpc_id = req.get("id")
            if method == "initialize":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {"protocolVersion": 1}})
            elif method == "session/new":
                cli_dir = gem_dir / "antigravity-cli"
                (cli_dir / "conversations").mkdir(parents=True, exist_ok=True)
                (cli_dir / "conversations" / "probe-sess.db").write_text("sqlite", encoding="utf-8")
                (cli_dir / "brain" / "probe-sess").mkdir(parents=True, exist_ok=True)
                (cli_dir / "brain" / "probe-sess" / "note.md").write_text("ephemeral", encoding="utf-8")
                proc.send_out(
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {
                            "sessionId": "probe-sess",
                            "_meta": {"antigravity": {"tier": {"name": "Google AI Pro"}}},
                        },
                    }
                )
            elif method == "session/close":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {}})

    fake_proc = _FakePipeProc(_mock_probe_child)
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("cli", encoding="utf-8")

    def _fake_popen(cmd, *a, **kw):
        spawned_cmds.append(list(cmd))
        return fake_proc

    with (
        patch("monika.infrastructure.auth.antigravity_profiles.harden_private_path"),
        patch("monika.infrastructure.auth.antigravity_bridge.find_agy_binary", return_value=fake_agy),
        patch("monika.infrastructure.auth.antigravity_bridge.subprocess.Popen", side_effect=_fake_popen),
        patch("monika.infrastructure.auth.antigravity_bridge.terminate_pid_tree", return_value=True),
    ):
        res = ag_launcher.probe_agy_cli_auth_status(timeout=5.0)
    fake_proc.close_pipes()
    assert res["installed"] is True
    assert res["authenticated"] is True
    assert res["tier"] == "Google AI Pro"
    assert "--disable-telemetry" in spawned_cmds[0]
    assert [r["method"] for r in fake_proc.recorded_requests] == ["initialize", "session/new", "session/close"]
    assert fake_proc.recorded_requests[0]["params"]["clientInfo"]["name"] == "agy-acp"
    assert fake_proc.recorded_requests[1]["params"]["_meta"] == {
        "disableBuiltInTools": True,
        "disable_built_in_tools": True,
    }
    assert not (sbx_dir / "AGENTS.md").exists()
    assert not (sbx_dir / "GEMINI.md").exists()
    assert not (gem_dir / "antigravity-cli" / "conversations" / "probe-sess.db").exists()
    assert not (gem_dir / "antigravity-cli" / "brain" / "probe-sess").exists()


def test_bridge_env_allowlist_and_isolated_gemini_dir(tmp_path: Path):
    with patch.dict(
        "os.environ",
        {
            "PATH": "/usr/bin",
            "HOME": str(tmp_path),
            "LOCALAPPDATA": str(tmp_path),
            "MT5_PASSWORD": "super-secret-mt5-password",
            "DATABASE_URL": "postgresql://user:pass@localhost/db",
            "TELEGRAM_BOT_TOKEN": "12345:SECRET",
            "OPENROUTER_API_KEY": "sk-or-v1-secret",
            "GEMINI_API_KEY": "AIzaSecret",
        },
        clear=True,
    ):
        clean_env = bridge_srv.build_clean_agy_env()
        assert clean_env["PATH"] == "/usr/bin"
        assert clean_env["HOME"] == str(tmp_path)
        for secret_key in (
            "MT5_PASSWORD",
            "DATABASE_URL",
            "TELEGRAM_BOT_TOKEN",
            "OPENROUTER_API_KEY",
            "GEMINI_API_KEY",
        ):
            assert secret_key not in clean_env

    iso_dir = bridge_srv.ensure_isolated_gemini_dir(tmp_path / "iso_gemini")
    cfg = json.loads((iso_dir / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
    assert cfg["agentMode"] == "default"
    assert cfg["toolPermission"] == "request-review"
    assert cfg["enableTerminalSandbox"] is True
    assert cfg["allowNonWorkspaceAccess"] is False
    assert cfg["includeDefaultCustomizations"] is False
    assert cfg["notifications"] is False

    sbx_dir = tmp_path / "iso_sandbox"
    sbx_dir.mkdir(parents=True, exist_ok=True)
    (sbx_dir / "AGENTS.md").write_text("stale agents", encoding="utf-8")
    (sbx_dir / "GEMINI.md").write_text("stale gemini", encoding="utf-8")
    bridge_srv.ensure_isolated_sandbox_dir(sbx_dir)
    assert not (sbx_dir / "AGENTS.md").exists()
    assert not (sbx_dir / "GEMINI.md").exists()

    blocks = bridge_srv._convert_messages_to_acp_prompt([{"role": "user", "content": "hello"}])
    assert "sandboxed reasoning api backend for monika" not in blocks[0]["text"].lower()
    assert blocks[0]["text"] == "<user>\nhello\n</user>"


def test_resolve_model_with_effort_all_models():
    assert bridge_srv.resolve_model_with_effort("gemini-3.8-flash", {"reasoning_effort": "low"}) == (
        "gemini-3.8-flash-low",
        "low",
    )
    assert bridge_srv.resolve_model_with_effort("gemini-3.8-flash", {"reasoning_effort": "none"}) == (
        "gemini-3.8-flash-low",
        "low",
    )
    assert bridge_srv.resolve_model_with_effort("gemini-3.8-flash", {"reasoning_effort": "xhigh"}) == (
        "gemini-3.8-flash-high",
        "high",
    )
    assert bridge_srv.resolve_model_with_effort("gemini-4-argon", {"reasoning_effort": "low"}) == (
        "gemini-4-argon-low",
        "low",
    )
    assert bridge_srv.resolve_model_with_effort("gemini-4-hydrogen", {"reasoning_effort": "xhigh"}) == (
        "gemini-4-hydrogen-xhigh",
        "xhigh",
    )
    assert bridge_srv.resolve_model_with_effort("gemini-4-hydrogen-xhigh", {}) == ("gemini-4-hydrogen-xhigh", "xhigh")
    assert bridge_srv.resolve_model_with_effort("gemini-4-neon", {"reasoning_effort": "xhigh"}) == (
        "gemini-4-neon-xhigh",
        "xhigh",
    )
    assert bridge_srv.resolve_model_with_effort("gemini-pro-orchestrator-g1-pro", {}) == (
        "gemini-pro-orchestrator-g1-pro",
        "high",
    )
    assert bridge_srv.resolve_model_with_effort("gemini-pro-orchestrator-neon", {}) == (
        "gemini-pro-orchestrator-neon",
        "high",
    )
    assert bridge_srv.resolve_model_with_effort("gpt-oss-120b", {}) == ("gpt-oss-120b-medium", "medium")
    assert bridge_srv.resolve_model_with_effort("antigravity:claude-sonnet-5.5", {"reasoning_effort": "medium"}) == (
        "claude-sonnet-5-5-medium",
        "medium",
    )


def test_select_deny_option_and_quota_banner_detection():
    assert bridge_srv._select_deny_option(
        [{"optionId": "allow_once", "kind": "allow_once"}, {"optionId": "rej_a", "kind": "reject_always"}]
    ) == {"outcome": {"outcome": "selected", "optionId": "rej_a"}}
    assert bridge_srv._select_deny_option([{"optionId": "rej_o", "kind": "reject_once"}]) == {
        "outcome": {"outcome": "selected", "optionId": "rej_o"}
    }
    assert bridge_srv._select_deny_option([{"optionId": "allow", "kind": "allow_always"}]) == {
        "outcome": {"outcome": "cancelled"}
    }

    hit, retry_sec = bridge_srv._is_quota_banner_text(
        "⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 159h16m8s.",
        usage=None,
    )
    assert hit is True
    assert 30 <= retry_sec <= 1800

    normal, _ = bridge_srv._is_quota_banner_text('{"action": "HOLD"}', usage={"inputTokens": 100, "outputTokens": 5})
    assert normal is False


def test_full_http_acp_bridge_roundtrip_auth_streaming_tools_and_permission_deny(tmp_path: Path, monkeypatch):
    gemini_dir = tmp_path / "gemini"
    sandbox_dir = tmp_path / "sandbox"

    def _mock_agy_child(proc: _FakePipeProc) -> None:
        while True:
            line = proc._child_in.readline()
            if not line:
                break
            req = json.loads(line)
            proc.recorded_requests.append(req)
            method = req.get("method")
            rpc_id = req.get("id")
            params = req.get("params") or {}

            if method == "initialize":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {"protocolVersion": 1}})
            elif method == "session/new":
                cli_dir = gemini_dir / "antigravity-cli"
                (cli_dir / "conversations").mkdir(parents=True, exist_ok=True)
                (cli_dir / "conversations" / "sess-1.db").write_text("sqlite", encoding="utf-8")
                (cli_dir / "brain" / "sess-1").mkdir(parents=True, exist_ok=True)
                (cli_dir / "brain" / "sess-1" / "trace.md").write_text("temp", encoding="utf-8")
                proc.send_out(
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {
                            "sessionId": "sess-1",
                            "_meta": {"antigravity": {"tier": {"name": "Google AI Pro", "id": "g1-pro-tier"}}},
                            "models": {"availableModels": [{"modelId": "gemini-4-hydrogen-xhigh"}]},
                        },
                    }
                )
            elif method == "session/set_model":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {}})
            elif method == "session/prompt":
                sid = params["sessionId"]
                blocks = params["prompt"]
                text_in = blocks[0]["text"]

                if "INJECT_PERMISSION" in text_in:
                    # Simulate hostile prompt attempting a shell/file permission request
                    proc.send_out(
                        {
                            "jsonrpc": "2.0",
                            "id": 9001,
                            "method": "session/request_permission",
                            "params": {
                                "sessionId": sid,
                                "options": [{"optionId": "deny_always", "kind": "reject_always"}],
                            },
                        }
                    )
                    perm_reply_line = proc._child_in.readline()
                    proc.permission_responses.append(json.loads(perm_reply_line))

                if "QUOTA_BANNER" in text_in:
                    proc.send_out(
                        {
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {
                                "sessionId": sid,
                                "update": {
                                    "sessionUpdate": "agent_message_chunk",
                                    "content": {
                                        "type": "text",
                                        "text": "⚠ Individual quota reached. Resets in 2m10s.",
                                    },
                                },
                            },
                        }
                    )
                    proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {"stopReason": "end_turn", "usage": None}})
                elif "TOOL_MODE" in text_in:
                    proc.send_out(
                        {
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {
                                "sessionId": sid,
                                "update": {
                                    "sessionUpdate": "agent_message_chunk",
                                    "content": {
                                        "type": "text",
                                        "text": 'Let me check.\n```tool_call\n{"name": "get_price", "arguments": {"symbol": "XAUUSD"}}\n```',
                                    },
                                },
                            },
                        }
                    )
                    proc.send_out(
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {"stopReason": "end_turn", "usage": {"inputTokens": 42, "outputTokens": 12}},
                        }
                    )
                else:
                    proc.send_out(
                        {
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {
                                "sessionId": sid,
                                "update": {
                                    "sessionUpdate": "agent_thought_chunk",
                                    "content": {"type": "text", "text": "thinking..."},
                                },
                            },
                        }
                    )
                    proc.send_out(
                        {
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {
                                "sessionId": sid,
                                "update": {
                                    "sessionUpdate": "agent_message_chunk",
                                    "content": {"type": "text", "text": '{"decision": "BUY"}'},
                                },
                            },
                        }
                    )
                    proc.send_out(
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {
                                "stopReason": "end_turn",
                                "usage": {"inputTokens": 100, "outputTokens": 15, "thoughtTokens": 5},
                            },
                        }
                    )
            elif method == "session/close":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {}})

    fake_proc = _FakePipeProc(_mock_agy_child)
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("cli", encoding="utf-8")
    state = bridge_srv.BridgeState()
    worker = bridge_srv.AntigravityACPWorker(state)
    spawned_cmds: list[list[str]] = []

    monkeypatch.setattr(bridge_srv, "_STATE", state)
    monkeypatch.setattr(bridge_srv, "_WORKER", worker)
    monkeypatch.setattr(bridge_srv, "MIN_SPACING_SEC", 0.0)
    monkeypatch.setattr(bridge_srv, "SPACING_JITTER_SEC", 0.0)
    monkeypatch.setattr(bridge_srv, "_BRIDGE_AUTH_TOKEN", "secret-boot-token")
    monkeypatch.setattr(bridge_srv, "find_agy_binary", lambda: fake_agy)
    monkeypatch.setattr(bridge_srv, "get_antigravity_gemini_dir", lambda: gemini_dir)
    monkeypatch.setattr(bridge_srv, "get_antigravity_sandbox_dir", lambda: sandbox_dir)
    monkeypatch.setattr(bridge_srv.subprocess, "Popen", _make_acp_popen(fake_proc, spawned_cmds))

    worker.ensure_ready(probe_auth=True)
    assert "--disable-telemetry" in spawned_cmds[0]
    init_reqs = [r for r in fake_proc.recorded_requests if r.get("method") == "initialize"]
    assert init_reqs[0]["params"]["clientInfo"]["name"] == "agy-acp"
    sess_new_reqs = [r for r in fake_proc.recorded_requests if r.get("method") == "session/new"]
    assert sess_new_reqs[0]["params"]["_meta"] == {
        "disableBuiltInTools": True,
        "disable_built_in_tools": True,
    }
    assert not (gemini_dir / "antigravity-cli" / "conversations" / "sess-1.db").exists()
    assert not (gemini_dir / "antigravity-cli" / "brain" / "sess-1").exists()
    server = ThreadingHTTPServer(("127.0.0.1", 0), bridge_srv.AntigravityBridgeHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    try:
        # 1. GET /v1/health without auth works and returns no wildcard CORS
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health", timeout=3.0) as h_resp:
            assert h_resp.headers.get("Access-Control-Allow-Origin") is None
            h_data = json.loads(h_resp.read().decode("utf-8"))
            assert h_data["healthy"] is True
            assert h_data["authenticated"] is True
            assert h_data["tier"] == "Google AI Pro"
            assert h_data["transport"] == "acp"

        # 2. Missing bearer token on POST /v1/chat/completions fails closed with 401
        bad_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(
                {"model": "gemini-4-hydrogen-xhigh", "messages": [{"role": "user", "content": "hi"}]}
            ).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_401:
            urllib.request.urlopen(bad_req, timeout=3.0)
        assert exc_401.value.code == 401

        # 3. Authenticated multimodal + permission denial request
        b64_img = base64.b64encode(b"pngbytes").decode("ascii")
        ok_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "gemini-4-hydrogen-xhigh",
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "INJECT_PERMISSION analyze"},
                                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_img}"}},
                            ],
                        }
                    ],
                }
            ).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer secret-boot-token"},
            method="POST",
        )
        with urllib.request.urlopen(ok_req, timeout=5.0) as resp:
            assert resp.headers.get("Access-Control-Allow-Origin") is None
            payload = json.loads(resp.read().decode("utf-8"))
            assert payload["choices"][0]["message"]["content"] == '{"decision": "BUY"}'
            assert payload["choices"][0]["message"]["reasoning_content"] == "thinking..."
            assert payload["usage"]["prompt_tokens"] == 100
            assert payload["usage"]["completion_tokens_details"]["reasoning_tokens"] == 5
        assert fake_proc.permission_responses[-1]["result"]["outcome"]["optionId"] == "deny_always"

        # Confirm multimodal block arrived in ACP prompt
        prompt_reqs = [r for r in fake_proc.recorded_requests if r.get("method") == "session/prompt"]
        assert prompt_reqs[-1]["params"]["prompt"][1] == {"type": "image", "mimeType": "image/png", "data": b64_img}

        # 4. Streaming with tools buffers raw ```tool_call block out of delta.content
        tool_stream_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "gemini-3.8-flash",
                    "stream": True,
                    "tools": [
                        {"type": "function", "function": {"name": "get_price", "parameters": {"type": "object"}}}
                    ],
                    "messages": [{"role": "user", "content": "TOOL_MODE"}],
                }
            ).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer secret-boot-token"},
            method="POST",
        )
        with urllib.request.urlopen(tool_stream_req, timeout=5.0) as s_resp:
            raw_sse = s_resp.read().decode("utf-8")
            assert "```tool_call" not in raw_sse
            assert "get_price" in raw_sse
            assert "[DONE]" in raw_sse

        # 5. Streaming quota banner pre-output converts cleanly into HTTP 429
        quota_stream_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "gemini-4-argon",
                    "stream": True,
                    "messages": [{"role": "user", "content": "QUOTA_BANNER"}],
                }
            ).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer secret-boot-token"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_429:
            urllib.request.urlopen(quota_stream_req, timeout=5.0)
        assert exc_429.value.code == 429
        err_body = json.loads(exc_429.value.read().decode("utf-8"))
        msg = err_body["error"]["message"].lower()
        assert "429 rate limit" in msg
        assert "rpm" not in msg and "tpm" not in msg and "retrydelay" not in msg

        # 6. Per-model cooldown is isolated: gemini-4-argon is in cooldown, gemini-3.8-flash still works!
        flash_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps({"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "ok"}]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer secret-boot-token"},
            method="POST",
        )
        with urllib.request.urlopen(flash_req, timeout=5.0) as ok_flash:
            assert ok_flash.status == 200
    finally:
        server.shutdown()
        server.server_close()
        worker.shutdown()
        fake_proc.close_pipes()


def test_option3_parallel_sessions_fifo_chunks_and_safe_cancel(tmp_path: Path, monkeypatch):
    """Verify Option 3 `--process-per-session` parallel N=2 turns, FIFO chunk ordering, bounded 429, and sibling safety."""
    from concurrent.futures import ThreadPoolExecutor

    prompt_started = threading.Event()
    release_first = threading.Event()
    cancelled_sids: list[str] = []

    def _concurrent_mock_child(proc: _FakePipeProc) -> None:
        session_counter = 0

        def _handle_prompt(req_id: int, req_sid: str, text_prompt: str) -> None:
            if "SLOW_CANCEL_ME" in text_prompt:
                prompt_started.set()
                release_first.wait(timeout=4.0)
                return
            if "FIFO_ORDER" in text_prompt:
                for tok in ("C1-", "C2-", "C3-", "C4"):
                    proc.send_out(
                        {
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {
                                "sessionId": req_sid,
                                "update": {
                                    "sessionUpdate": "agent_message_chunk",
                                    "content": {"type": "text", "text": tok},
                                },
                            },
                        }
                    )
            else:
                proc.send_out(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": req_sid,
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": f"OK:{req_sid}"},
                            },
                        },
                    }
                )
            proc.send_out(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"stopReason": "end_turn", "usage": {"inputTokens": 20, "outputTokens": 5}},
                }
            )

        while True:
            line = proc._child_in.readline()
            if not line:
                break
            req = json.loads(line)
            proc.recorded_requests.append(req)
            method = req.get("method")
            rpc_id = req.get("id")
            if method == "initialize":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {"protocolVersion": 1}})
            elif method == "session/new":
                session_counter += 1
                proc.send_out(
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {
                            "sessionId": f"par-{session_counter}",
                            "_meta": {"antigravity": {"tier": {"name": "Google AI Pro"}}},
                        },
                    }
                )
            elif method == "session/set_model":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {}})
            elif method == "session/cancel":
                cancelled_sids.append(str((req.get("params") or {}).get("sessionId")))
                release_first.set()
            elif method == "session/prompt":
                p_blocks = (req.get("params") or {}).get("prompt") or []
                txt = " ".join(str(b.get("text", "")) for b in p_blocks if isinstance(b, dict))
                req_sid = str((req.get("params") or {}).get("sessionId"))
                threading.Thread(target=_handle_prompt, args=(rpc_id, req_sid, txt), daemon=True).start()
            elif method == "session/close":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {}})

    fake_proc = _FakePipeProc(_concurrent_mock_child)
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("cli", encoding="utf-8")
    spawned_cmds: list[list[str]] = []

    state = bridge_srv.BridgeState(
        execution_sem=threading.BoundedSemaphore(2),
        admission_sem=threading.BoundedSemaphore(3),
    )
    worker = bridge_srv.AntigravityACPWorker(state, max_requests=10)

    monkeypatch.setattr(bridge_srv, "_STATE", state)
    monkeypatch.setattr(bridge_srv, "_WORKER", worker)
    monkeypatch.setattr(bridge_srv, "MAX_CONCURRENT_SESSIONS", 2)
    monkeypatch.setattr(bridge_srv, "BUSY_WAIT_SEC", 0.25)
    monkeypatch.setattr(bridge_srv, "MIN_SPACING_SEC", 0.0)
    monkeypatch.setattr(bridge_srv, "SPACING_JITTER_SEC", 0.0)
    monkeypatch.setattr(bridge_srv, "_BRIDGE_AUTH_TOKEN", "par-token")
    monkeypatch.setattr(bridge_srv, "find_agy_binary", lambda: fake_agy)
    monkeypatch.setattr(bridge_srv, "get_antigravity_gemini_dir", lambda: tmp_path / "gem")
    monkeypatch.setattr(bridge_srv, "get_antigravity_sandbox_dir", lambda: tmp_path / "sbx")
    monkeypatch.setattr(bridge_srv.subprocess, "Popen", _make_acp_popen(fake_proc, spawned_cmds))

    worker.ensure_ready(probe_auth=True)
    assert "--process-per-session" in spawned_cmds[0]

    server = ThreadingHTTPServer(("127.0.0.1", 0), bridge_srv.AntigravityBridgeHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    try:
        # 1. Verify /v1/health exports Option 3 concurrency fields
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health", timeout=3.0) as h_resp:
            hd = json.loads(h_resp.read().decode("utf-8"))
            assert hd["max_concurrent"] == 2
            assert hd["active_sessions"] == 0

        # 2. Strict FIFO chunk ordering under streaming mode
        fifo_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "gemini-3.8-flash",
                    "stream": True,
                    "messages": [{"role": "user", "content": "FIFO_ORDER"}],
                }
            ).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer par-token"},
            method="POST",
        )
        with urllib.request.urlopen(fifo_req, timeout=5.0) as f_resp:
            raw_lines = [ln[6:] for ln in f_resp.read().decode("utf-8").splitlines() if ln.startswith("data: ")]
        assembled = "".join(
            json.loads(ln)["choices"][0]["delta"].get("content", "") for ln in raw_lines if ln != "[DONE]"
        )
        assert assembled == "C1-C2-C3-C4"

        # 3. Single-turn timeout (504) on slow turn A does NOT kill sibling parallel turn B
        def _run_slow() -> int:
            try:
                worker.run_turn(
                    model_id="gemini-3.8-flash",
                    prompt_blocks=[{"type": "text", "text": "SLOW_CANCEL_ME"}],
                    timeout_sec=0.4,
                )
                return 200
            except bridge_srv.BridgeUpstreamError as exc:
                return exc.http_status

        def _run_fast() -> str:
            assert prompt_started.wait(timeout=2.0)
            res = worker.run_turn(
                model_id="gemini-3.8-flash",
                prompt_blocks=[{"type": "text", "text": "FAST_SIBLING"}],
                timeout_sec=5.0,
            )
            return res.text

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_slow = pool.submit(_run_slow)
            fut_fast = pool.submit(_run_fast)
            assert fut_fast.result(timeout=5.0).startswith("OK:par-")
            assert fut_slow.result(timeout=5.0) == 504

        assert len(cancelled_sids) >= 1
        assert worker.active_turns_count() == 0
        # Underlying pipe was NOT killed by sibling 504 timeout
        assert fake_proc.poll() is None

        # 4. Bounded admission saturation emits fast 429 cleanly without leaking semaphore permits
        assert state.admission_sem.acquire(blocking=False)
        assert state.admission_sem.acquire(blocking=False)
        assert state.admission_sem.acquire(blocking=False)
        try:
            sat_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                data=json.dumps(
                    {"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "hi"}]}
                ).encode(),
                headers={"Content-Type": "application/json", "Authorization": "Bearer par-token"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc_sat:
                urllib.request.urlopen(sat_req, timeout=3.0)
            assert exc_sat.value.code == 429
            body_sat = exc_sat.value.read().decode("utf-8").lower()
            assert "antigravity_bridge_busy" in body_sat
            assert "rpm" not in body_sat and "tpm" not in body_sat
        finally:
            state.admission_sem.release()
            state.admission_sem.release()
            state.admission_sem.release()

        # After 429 saturation, normal call still succeeds (no leaked semaphore permits)
        with urllib.request.urlopen(
            urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                data=json.dumps(
                    {"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "POST429"}]}
                ).encode(),
                headers={"Content-Type": "application/json", "Authorization": "Bearer par-token"},
                method="POST",
            ),
            timeout=5.0,
        ) as ok_after:
            assert ok_after.status == 200
    finally:
        release_first.set()
        server.shutdown()
        server.server_close()
        worker.shutdown()
        fake_proc.close_pipes()


def test_antigravity_provider_disables_non_streaming_fallback():
    from monika.infrastructure.providers.antigravity_provider import AntigravityProvider

    assert AntigravityProvider.supports_non_streaming is False


def test_recycle_if_epoch_defers_while_active_turn_running(tmp_path: Path):
    """Ensure recycle_if_epoch marks _recycle_pending instead of killing active sibling turns."""
    state = bridge_srv.BridgeState()
    worker = bridge_srv.AntigravityACPWorker(state, max_requests=10)
    mock_proc = MagicMock()
    mock_proc.pid = 99999
    mock_proc.poll.return_value = None
    worker._proc = mock_proc
    worker._epoch = 1
    worker._initialized = True
    worker._active_turns = 1

    worker.recycle_if_epoch(1)
    assert worker._recycle_pending is True
    assert worker._proc is mock_proc
    assert worker._epoch == 1

    worker._exit_active_turn()
    assert worker.active_turns_count() == 0
    with patch("monika.infrastructure.auth.acp_protocol.terminate_pid_tree") as mock_kill:
        worker.recycle_if_epoch(1)
        mock_kill.assert_called_once_with(99999, kill_process_group=True)
    assert worker._proc is None
    assert worker._epoch == 2


def test_per_model_family_hourly_soft_quota_isolation(tmp_path: Path, monkeypatch):
    """Verify MAX_REQUESTS_PER_HOUR throttles only the exhausted model family with 429."""

    def _mock_child(proc: _FakePipeProc) -> None:
        counter = 0
        while True:
            line = proc._child_in.readline()
            if not line:
                break
            req = json.loads(line)
            method = req.get("method")
            rpc_id = req.get("id")
            if method == "initialize":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {"protocolVersion": 1}})
            elif method == "session/new":
                counter += 1
                proc.send_out(
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {
                            "sessionId": f"hr-{counter}",
                            "_meta": {"antigravity": {"tier": {"name": "Google AI Pro"}}},
                        },
                    }
                )
            elif method == "session/set_model":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {}})
            elif method == "session/prompt":
                sid = str((req.get("params") or {}).get("sessionId"))
                proc.send_out(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": sid,
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": "ok"},
                            },
                        },
                    }
                )
                proc.send_out(
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {"stopReason": "end_turn", "usage": {"inputTokens": 10, "outputTokens": 2}},
                    }
                )
            elif method == "session/close":
                proc.send_out({"jsonrpc": "2.0", "id": rpc_id, "result": {}})

    fake_proc = _FakePipeProc(_mock_child)
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_text("cli", encoding="utf-8")
    state = bridge_srv.BridgeState()
    worker = bridge_srv.AntigravityACPWorker(state)

    monkeypatch.setattr(bridge_srv, "_STATE", state)
    monkeypatch.setattr(bridge_srv, "_WORKER", worker)
    monkeypatch.setattr(bridge_srv, "MIN_SPACING_SEC", 0.0)
    monkeypatch.setattr(bridge_srv, "SPACING_JITTER_SEC", 0.0)
    monkeypatch.setattr(bridge_srv, "MAX_REQUESTS_PER_HOUR", 2)
    monkeypatch.setattr(bridge_srv, "_BRIDGE_AUTH_TOKEN", "hourly-token")
    monkeypatch.setattr(bridge_srv, "find_agy_binary", lambda: fake_agy)
    monkeypatch.setattr(bridge_srv, "get_antigravity_gemini_dir", lambda: tmp_path / "gem")
    monkeypatch.setattr(bridge_srv, "get_antigravity_sandbox_dir", lambda: tmp_path / "sbx")
    monkeypatch.setattr(bridge_srv.subprocess, "Popen", _make_acp_popen(fake_proc))

    worker.ensure_ready(probe_auth=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), bridge_srv.AntigravityBridgeHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    def _post_chat(model: str) -> int:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps({"model": model, "messages": [{"role": "user", "content": "ping"}]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer hourly-token"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status

    try:
        assert _post_chat("gemini-3.8-flash-low") == 200
        assert _post_chat("gemini-3.8-flash-high") == 200
        with pytest.raises(urllib.error.HTTPError) as exc_429:
            _post_chat("gemini-3.8-flash-medium")
        assert exc_429.value.code == 429
        err_payload = json.loads(exc_429.value.read().decode("utf-8"))
        assert err_payload["error"]["code"] == "antigravity_soft_budget_exceeded"
        assert _post_chat("gemini-4-hydrogen-xhigh") == 200
    finally:
        server.shutdown()
        server.server_close()
        worker.shutdown()
        fake_proc.close_pipes()
