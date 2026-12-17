# ==============================================================================
# File: infrastructure/auth/antigravity_bridge.py
# ==============================================================================

"""
Antigravity Official ACP Bridge Management for Monika Trading Agent.

Eliminates spoofed OAuth flows, hardcoded IDE client secrets, and multi-account
token pooling. Instead, delegates exclusively to the user's locally installed
and authenticated Google Antigravity CLI (`agy acp --sandbox --stdio`) over a
hardened, isolated localhost HTTP->ACP bridge.
"""

from __future__ import annotations

from collections.abc import Iterable
import json
import logging
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from monika.core.security.env_sanitizer import get_sanitized_environment
from monika.infrastructure.auth.oauth_store import cross_process_auth_lock

logger = logging.getLogger(__name__)

BRIDGE_PROTOCOL_VERSION = "3.1.0"
DEFAULT_ANTIGRAVITY_PROXY_URL = os.environ.get("ANTIGRAVITY_PROXY_URL", "http://127.0.0.1:8877/v1")
DEFAULT_ACP_CLIENT_NAME = os.environ.get("ANTIGRAVITY_ACP_CLIENT_NAME", "agy-acp").strip() or "agy-acp"
DEFAULT_ACP_CLIENT_VERSION = os.environ.get("ANTIGRAVITY_ACP_CLIENT_VERSION", "1.0.0").strip() or "1.0.0"

_BRIDGE_TUNING_ENV_KEYS: tuple[str, ...] = (
    "ANTIGRAVITY_ACP_CLIENT_NAME",
    "ANTIGRAVITY_ACP_CLIENT_VERSION",
    "ANTIGRAVITY_TIMEOUT",
    "ANTIGRAVITY_MAX_REQUESTS_PER_HOUR",
    "ANTIGRAVITY_MAX_CONCURRENT",
    "ANTIGRAVITY_MAX_QUEUE",
    "ANTIGRAVITY_BUSY_WAIT_SEC",
    "ANTIGRAVITY_MIN_SPACING_SEC",
    "ANTIGRAVITY_SPACING_JITTER_SEC",
    "ANTIGRAVITY_MAX_WORKER_REQUESTS",
)

_BRIDGE_ENV_PASSTHROUGH_KEYS: tuple[str, ...] = (
    "HOME",
    "APPDATA",
    "LOCALAPPDATA",
    "USERPROFILE",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "MONIKA_HOME",
    "MONIKA_CONFIG_DIR",
    "MONIKA_DATA_DIR",
)

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def _safe_path_home() -> Path | None:
    """Resolve user home safely without raising when HOME/USERPROFILE is unset."""
    try:
        return Path.home()
    except RuntimeError:
        return None


def get_antigravity_home() -> Path:
    """Return the user's official Antigravity CLI config/auth directory."""
    home = _safe_path_home()
    if home is None:
        return Path(tempfile.gettempdir()) / "antigravity-cli"
    cli_home = home / ".gemini" / "antigravity-cli"
    if cli_home.exists():
        return cli_home
    antigravity_dir = home / ".antigravity"
    if antigravity_dir.exists():
        return antigravity_dir
    return cli_home


def get_antigravity_run_dir() -> Path:
    """Return private runtime directory under DATA_DIR for Antigravity ACP bridge state."""
    try:
        from monika.core.paths import get_data_dir

        run_dir = get_data_dir() / "run" / "antigravity"
    except Exception:
        run_dir = Path(tempfile.gettempdir()) / "monika_antigravity_run"
    run_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        try:
            os.chmod(run_dir, 0o700)
        except OSError as exc:
            logger.debug("POSIX chmod 0700 skipped on Antigravity run_dir: %s", exc)
    return run_dir


def get_antigravity_sandbox_dir() -> Path:
    """Return the isolated working directory used by the default Antigravity ACP profile."""
    from monika.infrastructure.auth.antigravity_profiles import resolve_profile_paths

    return resolve_profile_paths("default").sandbox_dir


def get_antigravity_gemini_dir() -> Path:
    """Return the isolated `--gemini-dir` used by the default Antigravity ACP profile."""
    from monika.infrastructure.auth.antigravity_profiles import resolve_profile_paths

    return resolve_profile_paths("default").profile_root


def get_antigravity_bridge_token(sandbox_dir: Path | None = None) -> str | None:
    """Read the per-boot local bearer token written by the running Antigravity bridge."""
    candidates: list[Path] = []
    if sandbox_dir is not None:
        candidates.append(sandbox_dir / ".bridge_token")
    run_dir = get_antigravity_run_dir()
    candidates.append(run_dir / ".bridge_token")
    candidates.append(run_dir / "sandbox" / ".bridge_token")
    for token_path in candidates:
        try:
            if token_path.is_file():
                token = token_path.read_text(encoding="utf-8").strip()
                if token:
                    return token
        except OSError as exc:
            logger.warning("[Antigravity] Unable to read local bridge token %s: %s", token_path, exc)
    return None


def find_agy_binary() -> Path | None:
    """Locate the official Google Antigravity CLI binary (`agy` / `agy.exe`)."""
    env_override = os.environ.get("ANTIGRAVITY_CLI_PATH", "").strip()
    if env_override:
        override_path = Path(env_override)
        if override_path.is_file():
            return override_path

    for exe_name in ("agy.exe", "agy") if sys.platform == "win32" else ("agy",):
        resolved = shutil.which(exe_name)
        if resolved:
            resolved_path = Path(resolved)
            if resolved_path.is_file():
                return resolved_path

    candidates: list[Path] = []
    home = _safe_path_home()
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            candidates.append(Path(local_app_data) / "agy" / "bin" / "agy.exe")
        if home is not None:
            candidates.append(home / "AppData" / "Local" / "agy" / "bin" / "agy.exe")
            candidates.append(home / ".gemini" / "antigravity-cli" / "bin" / "agy.exe")
    else:
        if home is not None:
            candidates.append(home / ".gemini" / "antigravity-cli" / "bin" / "agy")
            candidates.append(home / ".local" / "bin" / "agy")
        candidates.append(Path("/usr/local/bin/agy"))

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def is_antigravity_installed() -> bool:
    """Check whether the official Antigravity CLI (`agy`) binary is installed locally."""
    return find_agy_binary() is not None


def _role_uses_antigravity(role_cfg: dict[str, Any]) -> bool:
    """Return True if a task_role configuration selects the antigravity/agy provider."""
    from monika.core.config.antigravity_spec import is_antigravity_provider

    provider_val = role_cfg.get("provider")
    if isinstance(provider_val, str) and is_antigravity_provider(provider_val):
        return True
    if isinstance(provider_val, dict):
        for slot_prov in provider_val.values():
            if isinstance(slot_prov, str) and is_antigravity_provider(slot_prov):
                return True

    for key, value in role_cfg.items():
        if key in (
            "primary",
            "fallback",
            "fallbacks",
            "fallback_1",
            "fallback_2",
            "fallback_3",
            "fallback_4",
        ) or key.startswith("fallback_"):
            items = value if isinstance(value, list) else [value]
            for item in items:
                if isinstance(item, str) and item.strip():
                    lowered = item.strip().lower()
                    if lowered.startswith(("antigravity:", "antigravity/", "antigravity@", "agy:", "agy/", "agy@")):
                        return True
    return False


def is_antigravity_needed_in_settings(settings: dict[str, Any] | None) -> bool:
    """Check if settings or live UDMC catalog enable or actively reference the Antigravity provider."""
    if not isinstance(settings, dict):
        return False

    llm_cfg = settings.get("llm")
    if not isinstance(llm_cfg, dict):
        return False

    providers = llm_cfg.get("providers") or {}
    ag_cfg = providers.get("antigravity") or providers.get("agy") or {}
    if isinstance(ag_cfg, dict):
        if ag_cfg.get("enabled") is False:
            return False
        if ag_cfg.get("enabled") is True:
            return True

    from monika.core.models.resolver import resolve_model_entry
    from monika.core.models.store import ModelCatalogStore

    snap = ModelCatalogStore.get_instance().get_snapshot()
    if not snap.bootstrapped_from_seed:
        ag_spec = snap.provider_index.get("antigravity")
        if ag_spec is not None and ag_spec.enabled:
            return True

    task_roles = llm_cfg.get("task_roles") or {}
    if isinstance(task_roles, dict):
        for role_cfg in task_roles.values():
            if not isinstance(role_cfg, dict):
                continue
            if _role_uses_antigravity(role_cfg):
                return True
            for slot_val in role_cfg.values():
                if isinstance(slot_val, str) and slot_val.strip():
                    _, mspec = resolve_model_entry(slot_val.strip(), snap)
                    if mspec is not None and mspec.provider == "antigravity":
                        return True

    return False


def _normalize_bridge_urls(proxy_url: str | None = None) -> tuple[str, str, str, int]:
    """Normalize proxy URL into `(base_url, health_url, hostname, port)`. Fails closed on invalid URLs."""
    raw = (proxy_url or os.environ.get("ANTIGRAVITY_PROXY_URL") or DEFAULT_ANTIGRAVITY_PROXY_URL).strip().rstrip("/")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid Antigravity proxy URL: {raw!r}")

    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80

    base_url = raw if raw.endswith("/v1") else f"{raw}/v1"
    health_url = f"{base_url}/health"
    return base_url, health_url, parsed.hostname.lower(), port


def check_antigravity_bridge_health(proxy_url: str | None = None, timeout: float = 3.0) -> dict[str, Any]:
    """
    Probe the local Antigravity ACP bridge `/v1/health` endpoint without triggering LLM generation.

    Returns a dictionary with `running`, `healthy`, `authenticated`, `tier`,
    `version`, `transport`, `cooldown_remaining`, `auth_halted`, `status_code`,
    `proxy_url`, and `message`.
    """
    try:
        target_base, health_url, _, _ = _normalize_bridge_urls(proxy_url)
    except ValueError as exc:
        return {
            "running": False,
            "healthy": False,
            "authenticated": False,
            "tier": None,
            "version": None,
            "transport": None,
            "cooldown_remaining": 0.0,
            "auth_halted": False,
            "status_code": None,
            "proxy_url": str(proxy_url or DEFAULT_ANTIGRAVITY_PROXY_URL),
            "message": str(exc),
        }

    req = urllib.request.Request(health_url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw_body) if raw_body else {}
            if not isinstance(data, dict):
                data = {}
            authenticated = bool(data.get("authenticated", False))
            auth_halted = bool(data.get("auth_halted", False))
            version = data.get("version")
            transport = data.get("transport")
            reported_healthy = bool(data.get("healthy", data.get("status") == "healthy"))
            version_ok = version == BRIDGE_PROTOCOL_VERSION and transport == "acp"
            healthy = reported_healthy and authenticated and not auth_halted and version_ok
            return {
                "running": True,
                "healthy": healthy,
                "authenticated": authenticated,
                "tier": data.get("tier"),
                "version": version,
                "transport": transport,
                "default_profile": data.get("default_profile", "default"),
                "profiles": data.get("profiles") if isinstance(data.get("profiles"), dict) else {},
                "cooldown_remaining": float(data.get("cooldown_remaining", 0.0) or 0.0),
                "auth_halted": auth_halted,
                "auth_halt_reason": str(data.get("auth_halt_reason") or ""),
                "status_code": getattr(resp, "status", 200),
                "proxy_url": target_base,
                "message": str(data.get("message") or ("OK" if healthy else "Degraded or unauthenticated bridge")),
            }
    except urllib.error.HTTPError as exc:
        body_data: dict[str, Any] = {}
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
            parsed_err = json.loads(err_body)
            if isinstance(parsed_err, dict):
                body_data = parsed_err
        except Exception as parse_exc:
            logger.debug("Antigravity bridge error body JSON parse skipped: %s", parse_exc)
        return {
            "running": True,
            "healthy": False,
            "authenticated": bool(body_data.get("authenticated", False)),
            "tier": body_data.get("tier"),
            "version": body_data.get("version"),
            "transport": body_data.get("transport"),
            "cooldown_remaining": float(body_data.get("cooldown_remaining", 0.0) or 0.0),
            "auth_halted": bool(body_data.get("auth_halted", False)),
            "status_code": exc.code,
            "proxy_url": target_base,
            "message": f"Bridge responded HTTP {exc.code}: {body_data.get('message') or exc.reason}",
        }
    except Exception as exc:
        return {
            "running": False,
            "healthy": False,
            "authenticated": False,
            "tier": None,
            "version": None,
            "transport": None,
            "cooldown_remaining": 0.0,
            "auth_halted": False,
            "status_code": None,
            "proxy_url": target_base,
            "message": str(exc),
        }


def terminate_pid_tree(pid: int | None, *, kill_process_group: bool = False) -> bool:
    """Terminate a spawned process tree safely by PID."""
    if not pid or pid <= 0 or pid == os.getpid():
        return False
    try:
        if sys.platform == "win32":
            taskkill_exe = shutil.which("taskkill") or r"C:\Windows\System32\taskkill.exe"
            subprocess.run(
                [taskkill_exe, "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            return True
        if kill_process_group:
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
                return True
            except OSError as exc:
                logger.debug("Process group SIGTERM skipped for pid %s: %s", pid, exc)
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError as exc:
        logger.debug("[Antigravity] PID %d cleanup error: %s", pid, exc)
        return False


def _terminate_pid_tree(pid: int) -> bool:
    """Terminate a spawned process tree safely by PID."""
    return terminate_pid_tree(pid, kill_process_group=False)


def _is_antigravity_bridge_pid(pid: int) -> bool:
    """Verify OS process cmdline corresponds to the ACP bridge before termination."""
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        import psutil

        proc = psutil.Process(pid)
        cmdline = " ".join(proc.cmdline()).lower()
        return "antigravity_bridge_server" in cmdline or "monika.infrastructure.auth.acp_server" in cmdline
    except Exception:
        return False


def _wait_pid_exit(pid: int, timeout_sec: float = 3.0) -> None:
    if sys.platform == "win32":
        return
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.1)
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError as exc:
            logger.debug("Fallback SIGKILL skipped for pid %s: %s", pid, exc)


def safe_unlink_private_file(path: Path) -> None:
    """Remove a private runtime file, self-healing legacy Windows read/write-only ACLs."""
    try:
        path.unlink(missing_ok=True)
        return
    except PermissionError:
        from monika.infrastructure.auth.antigravity_profiles import harden_private_path

        harden_private_path(path, is_dir=False)
    except OSError as exc:
        logger.debug("[Antigravity] Unable to unlink private file %s: %s", path, exc)
        return
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("[Antigravity] Failed to unlink private file %s after ACL repair: %s", path, exc)


def _kill_tracked_bridge_pid(sandbox_dir: Path) -> bool:
    """Terminate only a verified antigravity bridge process tracked in `.bridge.pid`."""
    run_dir = get_antigravity_run_dir()
    pid_candidates: list[Path] = []
    for cand in (sandbox_dir / ".bridge.pid", run_dir / ".bridge.pid", run_dir / "sandbox" / ".bridge.pid"):
        if cand not in pid_candidates:
            pid_candidates.append(cand)

    pid_path = next((p for p in pid_candidates if p.is_file()), None)
    if pid_path is None:
        return False

    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
    except OSError, ValueError:
        safe_unlink_private_file(pid_path)
        return False

    try:
        if not _is_antigravity_bridge_pid(pid):
            logger.warning("[Antigravity] Refusing PID %d cleanup: cmdline is not ACP bridge.", pid)
            return False
        killed = _terminate_pid_tree(pid)
        if killed:
            _wait_pid_exit(pid, timeout_sec=3.0)
        return killed
    finally:
        safe_unlink_private_file(pid_path)


def _build_agy_clean_env(extra_keys: Iterable[str] = ()) -> dict[str, str]:
    """Build a sanitized allowlist environment for `agy` without trading/broker secrets."""
    clean_env = get_sanitized_environment()
    for key in _BRIDGE_ENV_PASSTHROUGH_KEYS:
        val = os.environ.get(key)
        if val:
            clean_env[key] = val
    for key in extra_keys:
        val = os.environ.get(key)
        if val is not None and val != "":
            clean_env[key] = val
    return clean_env


def _build_bridge_process_env(port: int, agy_path: Path | None) -> dict[str, str]:
    """Build a sanitized environment for the bridge daemon without trading/broker secrets."""
    clean_env = _build_agy_clean_env()
    clean_env["ANTIGRAVITY_PORT"] = str(port)
    clean_env["PYTHONUNBUFFERED"] = "1"
    vault_key = os.environ.get("MONIKA_VAULT_KEY")
    if vault_key:
        clean_env["MONIKA_VAULT_KEY"] = vault_key
    if agy_path is not None:
        clean_env["ANTIGRAVITY_CLI_PATH"] = str(agy_path)
    for key in _BRIDGE_TUNING_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None and val != "":
            clean_env[key] = val
    return clean_env


from monika.infrastructure.auth._antigravity_bridge_launcher import (
    _wait_rpc_response as _wait_rpc_response,
    cleanup_ephemeral_session_artifacts as cleanup_ephemeral_session_artifacts,
    ensure_antigravity_bridge_running as ensure_antigravity_bridge_running,
    ensure_isolated_gemini_dir as ensure_isolated_gemini_dir,
    ensure_isolated_sandbox_dir as ensure_isolated_sandbox_dir,
    probe_agy_cli_auth_status as probe_agy_cli_auth_status,
)
