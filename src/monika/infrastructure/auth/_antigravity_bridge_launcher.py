"""Isolated sandbox preparation, ACP auth probing, and daemon launcher for Antigravity bridge."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import queue
import shutil
import sys
import threading
from typing import Any

from monika.infrastructure.auth import antigravity_bridge as _bridge


def cleanup_ephemeral_session_artifacts(gemini_dir: Path, session_id: str | None = None) -> None:
    """Prune ephemeral ACP conversation DBs and brain directories under isolated `--gemini-dir`."""
    for dir_name in ("antigravity-acp", "antigravity-cli"):
        cli_dir = gemini_dir / dir_name
        conv_dir = cli_dir / "conversations"
        brain_dir = cli_dir / "brain"

        if session_id is not None:
            clean_sid = session_id.strip()
            if not clean_sid or "/" in clean_sid or "\\" in clean_sid or ".." in clean_sid:
                return
            for suffix in (".db", ".db-wal", ".db-shm"):
                try:
                    (conv_dir / f"{clean_sid}{suffix}").unlink(missing_ok=True)
                except OSError as exc:
                    _bridge.logger.debug("Failed removing ACP conversation artifact %s%s: %s", clean_sid, suffix, exc)
            shutil.rmtree(brain_dir / clean_sid, ignore_errors=True)
            continue

        if conv_dir.is_dir():
            for db_path in conv_dir.glob("*.db*"):
                try:
                    if db_path.is_file():
                        db_path.unlink(missing_ok=True)
                except OSError as exc:
                    _bridge.logger.debug("Failed removing ACP conversation DB %s: %s", db_path, exc)
        if brain_dir.is_dir():
            for child in brain_dir.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    try:
                        child.unlink(missing_ok=True)
                    except OSError as exc:
                        _bridge.logger.debug("Failed removing ACP brain file %s: %s", child, exc)


def ensure_isolated_gemini_dir(base_dir: Path | None = None, *, prune_existing: bool = False) -> Path:
    """Create isolated `--gemini-dir` overriding user settings with strict permission-deny defaults."""
    gemini_dir = base_dir or _bridge.get_antigravity_gemini_dir()
    cli_dir = gemini_dir / "antigravity-cli"
    cli_dir.mkdir(parents=True, exist_ok=True)
    settings_path = cli_dir / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "agentMode": "default",
                "toolPermission": "request-review",
                "enableTerminalSandbox": True,
                "allowNonWorkspaceAccess": False,
                "includeDefaultCustomizations": False,
                "notifications": False,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if prune_existing:
        cleanup_ephemeral_session_artifacts(gemini_dir)
    return gemini_dir


def ensure_isolated_sandbox_dir(base_dir: Path | None = None) -> Path:
    """Create isolated sandbox working directory with no workspace rule files."""
    sandbox_dir = base_dir or _bridge.get_antigravity_sandbox_dir()
    sandbox_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        for d in (sandbox_dir.parent, sandbox_dir):
            try:
                os.chmod(d, 0o700)
            except OSError as exc:
                _bridge.logger.debug("Failed chmod 0o700 on %s: %s", d, exc)
    for doc_name in ("AGENTS.md", "GEMINI.md"):
        (sandbox_dir / doc_name).unlink(missing_ok=True)
    return sandbox_dir


def _wait_rpc_response(
    msg_queue: queue.Queue[dict[str, Any] | None], target_id: int, deadline: float
) -> dict[str, Any]:
    """Wait on stdout queue until response with `target_id` arrives or deadline expires."""
    while True:
        remaining = deadline - _bridge.time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for ACP rpc id={target_id}")
        item = msg_queue.get(timeout=remaining)
        if item is None:
            raise EOFError("ACP process closed stdout unexpectedly")
        if item.get("id") == target_id:
            return item


def probe_agy_cli_auth_status(
    timeout: float = 8.0,
    profile: Any = None,
    profile_id: str = "default",
) -> dict[str, Any]:
    """
    Verify official Antigravity CLI login status via a zero-inference
    `initialize -> session/new -> session/close` ACP handshake in isolated sandbox.

    Never reads token files directly and consumes zero inference tokens.
    """
    agy_bin = _bridge.find_agy_binary()
    if agy_bin is None:
        return {
            "installed": False,
            "authenticated": False,
            "tier": None,
            "agy_path": None,
            "message": "Antigravity CLI binary `agy` not found",
        }

    from monika.core.config.antigravity_spec import AntigravityProfileConfig
    from monika.infrastructure.auth.antigravity_profiles import (
        APP_DATA_DIR_NAME,
        ensure_isolated_profile_dir,
        prepare_profile_environment,
        resolve_profile_paths,
        verify_profile_hygiene,
    )

    spec = profile if isinstance(profile, AntigravityProfileConfig) else AntigravityProfileConfig()
    paths = resolve_profile_paths(profile_id)
    gemini_dir = paths.profile_root
    sandbox_dir = paths.sandbox_dir
    probe_tmp = paths.runtime_temp_root / "probe"

    popen_kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(_bridge.subprocess, "CREATE_NO_WINDOW", 0x08000000)

    proc: _bridge.subprocess.Popen[str] | None = None
    msg_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
    sid = ""
    try:
        ensure_isolated_profile_dir(spec, paths)
        verify_profile_hygiene(paths)
        clean_env = prepare_profile_environment(spec, paths, probe_tmp)
        cmd = [
            str(agy_bin),
            "acp",
            "--include-default-customizations=false",
            "--gemini-dir",
            str(gemini_dir),
            "--app-data-dir",
            APP_DATA_DIR_NAME,
            "--sandbox",
            "--stdio",
            "--disable-telemetry",
        ]
        proc = _bridge.subprocess.Popen(
            cmd,
            cwd=str(sandbox_dir),
            env=clean_env,
            stdin=_bridge.subprocess.PIPE,
            stdout=_bridge.subprocess.PIPE,
            stderr=_bridge.subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **popen_kwargs,
        )
        if proc.stdin is None or proc.stdout is None:
            return {
                "installed": True,
                "authenticated": False,
                "tier": None,
                "agy_path": str(agy_bin),
                "message": "ACP stdio pipes unavailable",
            }

        stdout_stream = proc.stdout

        def _drain() -> None:
            try:
                for line in stdout_stream:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            msg_queue.put(parsed)
                    except json.JSONDecodeError:
                        continue
            finally:
                msg_queue.put(None)

        threading.Thread(target=_drain, daemon=True).start()
        deadline = _bridge.time.monotonic() + max(timeout, 2.0)

        init_resp: dict[str, Any] | None = None
        for proto_ver in (2, 1):
            proc.stdin.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": proto_ver,
                            "clientCapabilities": {},
                            "clientInfo": {
                                "name": _bridge.DEFAULT_ACP_CLIENT_NAME,
                                "version": _bridge.DEFAULT_ACP_CLIENT_VERSION,
                            },
                        },
                    }
                )
                + "\n"
            )
            proc.stdin.flush()
            init_resp = _wait_rpc_response(msg_queue, 1, deadline)
            err_obj = init_resp.get("error")
            if not (isinstance(err_obj, dict) and err_obj.get("code") in (-32602, -32600)):
                break

        rpc_id = 2
        if spec.auth_method in ("gemini-api-key", "agent-platform"):
            proc.stdin.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "method": "authenticate",
                        "params": {"methodId": spec.auth_method},
                    }
                )
                + "\n"
            )
            proc.stdin.flush()
            auth_resp = _wait_rpc_response(msg_queue, rpc_id, deadline)
            if "error" in auth_resp and auth_resp["error"]:
                err = auth_resp["error"]
                err_msg = str(err.get("message") if isinstance(err, dict) else err)
                return {
                    "installed": True,
                    "authenticated": False,
                    "tier": None,
                    "agy_path": str(agy_bin),
                    "message": err_msg,
                }
            rpc_id += 1

        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "method": "session/new",
                    "params": {
                        "cwd": str(sandbox_dir),
                        "mcpServers": [],
                        "_meta": {
                            "disableBuiltInTools": True,
                            "disable_built_in_tools": True,
                        },
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        sess_resp = _wait_rpc_response(msg_queue, rpc_id, deadline)

        if "error" in sess_resp and sess_resp["error"]:
            err = sess_resp["error"]
            err_msg = str(err.get("message") if isinstance(err, dict) else err)
            return {
                "installed": True,
                "authenticated": False,
                "tier": None,
                "agy_path": str(agy_bin),
                "message": err_msg,
            }

        result = sess_resp.get("result") or {}
        sid = str(result.get("sessionId") or "")
        tier_obj = (result.get("_meta") or {}).get("antigravity", {}).get("tier")
        tier_name = tier_obj.get("name") if isinstance(tier_obj, dict) else None
        if sid:
            try:
                proc.stdin.write(
                    json.dumps(
                        {"jsonrpc": "2.0", "id": rpc_id + 1, "method": "session/close", "params": {"sessionId": sid}}
                    )
                    + "\n"
                )
                proc.stdin.flush()
            except OSError as exc:
                _bridge.logger.debug("Failed flushing session/close notification: %s", exc)
        return {
            "installed": True,
            "authenticated": bool(sid),
            "tier": tier_name,
            "agy_path": str(agy_bin),
            "message": "OK" if sid else "Empty ACP sessionId",
        }
    except Exception as exc:
        return {
            "installed": True,
            "authenticated": False,
            "tier": None,
            "agy_path": str(agy_bin),
            "message": str(exc),
        }
    finally:
        if proc is not None:
            if sys.platform == "win32" and proc.poll() is None:
                _bridge._terminate_pid_tree(proc.pid)
            try:
                if proc.stdin:
                    proc.stdin.close()
            except OSError as exc:
                _bridge.logger.debug("Failed closing probe proc stdin: %s", exc)
            if sys.platform != "win32" and proc.poll() is None:
                _bridge._terminate_pid_tree(proc.pid)
        if sid:
            cleanup_ephemeral_session_artifacts(gemini_dir, sid)
        shutil.rmtree(probe_tmp, ignore_errors=True)


def ensure_antigravity_bridge_running(proxy_url: str | None = None, wait_seconds: float = 12.0) -> bool:
    """
    Ensure the local ACP `antigravity_bridge_server.py` daemon is running and version-compatible.

    Protected by `_bridge.cross_process_auth_lock` so concurrent daemon/startup probes do not race.
    Returns True if the bridge is reachable, version-matched (`2.0.0`), and authenticated.
    """
    try:
        target_base, _, hostname, port = _bridge._normalize_bridge_urls(proxy_url)
    except ValueError as exc:
        _bridge.logger.error("[Antigravity] %s", exc)
        return False

    initial_health = _bridge.check_antigravity_bridge_health(target_base, timeout=1.5)
    if initial_health.get("healthy"):
        return True

    if hostname not in _bridge._LOOPBACK_HOSTS:
        _bridge.logger.warning(
            "[Antigravity] Non-local proxy %s is not healthy: %s", target_base, initial_health.get("message")
        )
        return False

    agy_binary = _bridge.find_agy_binary()
    if agy_binary is None:
        _bridge.logger.warning("[Antigravity] Official `agy` CLI binary not found; cannot launch bridge.")
        return False

    repo_root = Path(__file__).resolve().parents[4]

    sandbox_dir = _bridge.get_antigravity_sandbox_dir()
    sandbox_dir.mkdir(parents=True, exist_ok=True)

    with _bridge.cross_process_auth_lock("antigravity_bridge_spawn"):
        recheck = _bridge.check_antigravity_bridge_health(target_base, timeout=1.5)
        if recheck.get("healthy"):
            return True

        if recheck.get("running"):
            if recheck.get("version") == _bridge.BRIDGE_PROTOCOL_VERSION and not recheck.get("authenticated"):
                _bridge.logger.warning(
                    "[Antigravity] Local bridge v%s is running but NOT authenticated. Run `agy acp --login` or `python -m monika.interfaces.cli.main auth login antigravity`.",
                    _bridge.BRIDGE_PROTOCOL_VERSION,
                )
                return False

            _bridge.logger.warning(
                "[Antigravity] Port %d hosts stale/degraded bridge (version=%s, transport=%s). Attempting tracked restart.",
                port,
                recheck.get("version"),
                recheck.get("transport"),
            )
            if _bridge._kill_tracked_bridge_pid(sandbox_dir):
                _bridge.time.sleep(0.5)
            else:
                _bridge.logger.error(
                    "[Antigravity] Existing process on %s has no tracked `.bridge.pid`; stop the stale process manually.",
                    target_base,
                )
                return False

        try:
            from monika.infrastructure.auth.antigravity_profiles import retire_stale_runtime_temp_dirs

            retire_stale_runtime_temp_dirs(_bridge.get_antigravity_run_dir())
        except Exception as exc:
            _bridge.logger.debug("Failed retiring stale Antigravity runtime temp dirs: %s", exc)

        child_env = _bridge._build_bridge_process_env(port=port, agy_path=agy_binary)
        log_path = _bridge.get_antigravity_run_dir() / "bridge.log"

        creation_flags = 0
        popen_kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            creation_flags = getattr(_bridge.subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
                _bridge.subprocess, "DETACHED_PROCESS", 0x00000008
            )
            popen_kwargs["creationflags"] = creation_flags
        else:
            popen_kwargs["start_new_session"] = True

        try:
            with open(log_path, "ab") as log_file:
                _bridge.subprocess.Popen(
                    [sys.executable, "-m", "monika.infrastructure.auth.acp_server"],
                    cwd=str(repo_root if repo_root.is_dir() else sandbox_dir),
                    env=child_env,
                    stdin=_bridge.subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=log_file,
                    **popen_kwargs,
                )
        except OSError as exc:
            _bridge.logger.error("[Antigravity] Failed to spawn bridge server: %s", exc)
            return False

        deadline = _bridge.time.monotonic() + max(wait_seconds, 1.0)
        while _bridge.time.monotonic() < deadline:
            _bridge.time.sleep(0.35)
            probe = _bridge.check_antigravity_bridge_health(target_base, timeout=1.5)
            if probe.get("healthy"):
                _bridge.logger.info(
                    "[Antigravity] ACP Bridge v%s ready at %s (tier=%s).",
                    probe.get("version"),
                    target_base,
                    probe.get("tier"),
                )
                return True
            if (
                probe.get("running")
                and probe.get("version") == _bridge.BRIDGE_PROTOCOL_VERSION
                and not probe.get("authenticated")
            ):
                _bridge.logger.warning(
                    "[Antigravity] ACP Bridge started but `agy` CLI session is not authenticated (tier=%s). Run `agy acp --login`.",
                    probe.get("tier"),
                )
                return False

    _bridge.logger.error("[Antigravity] Timed out waiting for ACP bridge health at %s", target_base)
    return False
