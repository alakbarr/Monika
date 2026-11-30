"""OS isolation, CLI discovery, version probing, and 3-rule security sandbox for OpenCode v2 ACP."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Optional

logger = logging.getLogger("TradingAgent.Providers.OpenCode.ACPSandbox")

_CLEAN_ENV_ALLOWLIST_UPPER: frozenset[str] = frozenset(
    {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "HOME",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "TEMP",
        "TMP",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
    }
)

_SEMVER_RE = re.compile(r"\bv?(\d+)\.(\d+)\.(\d+)\b")


def _resolve_windows_npm_binary(candidate: str) -> str:
    """Resolve npm .cmd/.ps1 shims on Windows directly to the native @opencode/cli binary when present."""
    lower = candidate.lower()
    if lower.endswith((".cmd", ".ps1")):
        native_exe = Path(candidate).parent / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
        if native_exe.is_file():
            return str(native_exe)
    return candidate


def find_opencode_binary(cli_path: Optional[str] = None) -> Optional[str]:
    """Locate the local OpenCode CLI binary, resolving Windows npm wrappers to opencode.exe."""
    explicit = (cli_path or os.getenv("OPENCODE_CLI_PATH") or "").strip()
    if explicit:
        if Path(explicit).is_file():
            return _resolve_windows_npm_binary(explicit)
        found_explicit = shutil.which(explicit)
        if found_explicit:
            return _resolve_windows_npm_binary(found_explicit)
        return None

    found = shutil.which("opencode")
    if found:
        return _resolve_windows_npm_binary(found)
    return None


def probe_opencode_cli_version(binary: str, timeout: float = 3.0) -> tuple[bool, str]:
    """Run ``<binary> --version`` offline and verify OpenCode v2+ compatibility (fail closed)."""
    try:
        proc = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except Exception as exc:
        return False, f"probe_failed:{exc}"

    raw = (proc.stdout or proc.stderr or "").strip()
    if proc.returncode != 0:
        return False, f"exit_{proc.returncode}:{raw}"

    match = _SEMVER_RE.search(raw)
    if match is None:
        return False, raw or "unknown_version"

    major = int(match.group(1))
    return major >= 2, raw


def build_clean_opencode_env(
    *,
    in_memory_db: bool = True,
    api_key: Optional[str] = None,
    source_env: Optional[Mapping[str, str]] = None,
) -> dict[str, str]:
    """Construct a minimal allowlisted subprocess environment stripped of all Monika secrets."""
    src = source_env if source_env is not None else os.environ
    env: dict[str, str] = {}
    for key, val in src.items():
        if key.upper() in _CLEAN_ENV_ALLOWLIST_UPPER:
            env[key] = val

    if in_memory_db:
        env["OPENCODE_DB"] = ":memory:"

    if api_key and api_key.strip():
        env["OPENCODE_API_KEY"] = api_key.strip()

    return env


def write_sandbox_opencode_config(
    target_dir: Path,
    *,
    allow_mcp_server_name: Optional[str] = None,
) -> Path:
    """Write OpenCode v2 project-precedence 3-rule security sandbox config into ``.opencode/opencode.jsonc``."""
    cfg_dir = target_dir / ".opencode"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    rules: list[dict[str, str]] = [
        {"action": "*", "resource": "*", "effect": "ask"},
        {"action": "execute", "resource": "*", "effect": "deny"},
    ]
    if allow_mcp_server_name:
        rules.append({"action": f"{allow_mcp_server_name}_*", "resource": "*", "effect": "allow"})

    cfg_path = cfg_dir / "opencode.jsonc"
    cfg_path.write_text(json.dumps({"permissions": rules}, indent=2), encoding="utf-8")
    return cfg_path


def kill_process_tree(pid: int) -> None:
    """Deterministically terminate a subprocess and any descendants without raising."""
    if pid <= 0:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=5.0,
                check=False,
            )
        except Exception as exc:
            logger.debug("taskkill failed for PID %s: %s", pid, exc)
        return

    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    killpg_fn = getattr(os, "killpg", None)
    if callable(killpg_fn):
        try:
            killpg_fn(pid, sigkill)
            return
        except OSError:
            logger.debug("killpg failed for PID %s; falling back to os.kill", pid)
    try:
        os.kill(pid, sigkill)
    except OSError as exc:
        logger.debug("os.kill failed for PID %s: %s", pid, exc)


__all__ = [
    "build_clean_opencode_env",
    "find_opencode_binary",
    "kill_process_tree",
    "probe_opencode_cli_version",
    "write_sandbox_opencode_config",
]
