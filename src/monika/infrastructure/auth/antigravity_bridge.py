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

BRIDGE_PROTOCOL_VERSION = "2.0.0"
DEFAULT_ANTIGRAVITY_PROXY_URL = os.environ.get("ANTIGRAVITY_PROXY_URL", "http://127.0.0.1:8877/v1")
DEFAULT_ACP_CLIENT_NAME = os.environ.get("ANTIGRAVITY_ACP_CLIENT_NAME", "agy-acp").strip() or "agy-acp"
DEFAULT_ACP_CLIENT_VERSION = os.environ.get("ANTIGRAVITY_ACP_CLIENT_VERSION", "1.0.0").strip() or "1.0.0"

_BRIDGE_TUNING_ENV_KEYS: tuple[str, ...] = (
    "ANTIGRAVITY_ACP_CLIENT_NAME",
    "ANTIGRAVITY_ACP_CLIENT_VERSION",
    "ANTIGRAVITY_MAX_REQUESTS_PER_HOUR",
    "ANTIGRAVITY_MAX_CONCURRENT",
    "ANTIGRAVITY_MAX_QUEUE",
    "ANTIGRAVITY_BUSY_WAIT_SEC",
    "ANTIGRAVITY_MIN_SPACING_SEC",
    "ANTIGRAVITY_SPACING_JITTER_SEC",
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
        except OSError:
            logging.getLogger("monika.suppressed").debug("suppressed")
    return run_dir


def get_antigravity_sandbox_dir() -> Path:
    """Return the isolated working directory used by the Monika Antigravity ACP bridge."""
    return get_antigravity_run_dir() / "sandbox"


def get_antigravity_gemini_dir() -> Path:
    """Return the isolated --gemini-dir used by the Monika Antigravity ACP bridge."""
    return get_antigravity_run_dir() / "gemini"


def get_antigravity_bridge_token(sandbox_dir: Path | None = None) -> str | None:
    """Read the per-boot local bearer token written by the running Antigravity bridge."""
    token_path = (sandbox_dir or get_antigravity_sandbox_dir()) / ".bridge_token"
    try:
        if token_path.is_file():
            token = token_path.read_text(encoding="utf-8").strip()
            return token or None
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
    provider_val = role_cfg.get("provider")
    if isinstance(provider_val, str) and provider_val.strip().lower() in ("antigravity", "agy"):
        return True
    if isinstance(provider_val, dict):
        for slot_prov in provider_val.values():
            if isinstance(slot_prov, str) and slot_prov.strip().lower() in ("antigravity", "agy"):
                return True

    for key, value in role_cfg.items():
        if key in ("primary", "fallback_1", "fallback_2", "fallback_3", "fallback_4") or key.startswith("fallback_"):
            if isinstance(value, str) and value.strip().lower().startswith(
                ("antigravity:", "antigravity/", "agy:", "agy/")
            ):
                return True
    return False


def is_antigravity_needed_in_settings(settings: dict[str, Any] | None) -> bool:
    """Check if settings explicitly enable or actively reference the Antigravity provider."""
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

    task_roles = llm_cfg.get("task_roles") or {}
    if isinstance(task_roles, dict):
        for role_cfg in task_roles.values():
            if isinstance(role_cfg, dict) and _role_uses_antigravity(role_cfg):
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
                "cooldown_remaining": float(data.get("cooldown_remaining", 0.0) or 0.0),
                "auth_halted": auth_halted,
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
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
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
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")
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


def _kill_tracked_bridge_pid(sandbox_dir: Path) -> bool:
    """Terminate only a verified antigravity bridge process tracked in sandbox `.bridge.pid`."""
    pid_path = sandbox_dir / ".bridge.pid"
    if not pid_path.is_file():
        return False

    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
    except OSError, ValueError:
        pid_path.unlink(missing_ok=True)
        return False

    try:
        if not _is_antigravity_bridge_pid(pid):
            logger.warning("[Antigravity] Refusing PID %d cleanup: cmdline is not ACP bridge.", pid)
            return False
        return _terminate_pid_tree(pid)
    finally:
        pid_path.unlink(missing_ok=True)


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
    if agy_path is not None:
        clean_env["ANTIGRAVITY_CLI_PATH"] = str(agy_path)
    for key in _BRIDGE_TUNING_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None and val != "":
            clean_env[key] = val
    return clean_env


def cleanup_ephemeral_session_artifacts(gemini_dir: Path, session_id: str | None = None) -> None:
    """Prune ephemeral ACP conversation DBs and brain directories under isolated `--gemini-dir`."""
    cli_dir = gemini_dir / "antigravity-cli"
    conv_dir = cli_dir / "conversations"
    brain_dir = cli_dir / "brain"

    if session_id is not None:
        clean_sid = session_id.strip()
        if not clean_sid or "/" in clean_sid or "\\" in clean_sid or ".." in clean_sid:
            return
        for suffix in (".db", ".db-wal", ".db-shm"):
            try:
                (conv_dir / f"{clean_sid}{suffix}").unlink(missing_ok=True)
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        shutil.rmtree(brain_dir / clean_sid, ignore_errors=True)
        return

    if conv_dir.is_dir():
        for db_path in conv_dir.glob("*.db*"):
            try:
                if db_path.is_file():
                    db_path.unlink(missing_ok=True)
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")
    if brain_dir.is_dir():
        for child in brain_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink(missing_ok=True)
                except OSError:
                    logging.getLogger("monika.suppressed").debug("suppressed")


def ensure_isolated_gemini_dir(base_dir: Path | None = None, *, prune_existing: bool = False) -> Path:
    """Create isolated `--gemini-dir` overriding user settings with strict permission-deny defaults."""
    gemini_dir = base_dir or get_antigravity_gemini_dir()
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
    sandbox_dir = base_dir or get_antigravity_sandbox_dir()
    sandbox_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        for d in (sandbox_dir.parent, sandbox_dir):
            try:
                os.chmod(d, 0o700)
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")
    for doc_name in ("AGENTS.md", "GEMINI.md"):
        (sandbox_dir / doc_name).unlink(missing_ok=True)
    return sandbox_dir


def _prepare_isolated_probe_dirs() -> tuple[Path, Path]:
    """Ensure isolated `--gemini-dir` and sandbox `cwd` exist before ACP auth probing."""
    gemini_dir = ensure_isolated_gemini_dir(prune_existing=False)
    sandbox_dir = ensure_isolated_sandbox_dir()
    return gemini_dir, sandbox_dir


def _wait_rpc_response(
    msg_queue: queue.Queue[dict[str, Any] | None], target_id: int, deadline: float
) -> dict[str, Any]:
    """Wait on stdout queue until response with `target_id` arrives or deadline expires."""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for ACP rpc id={target_id}")
        item = msg_queue.get(timeout=remaining)
        if item is None:
            raise EOFError("ACP process closed stdout unexpectedly")
        if item.get("id") == target_id:
            return item


def probe_agy_cli_auth_status(timeout: float = 8.0) -> dict[str, Any]:
    """
    Verify official OS-level Antigravity CLI login status via a zero-inference
    `initialize -> session/new -> session/close` ACP handshake in isolated sandbox.

    Never reads token files directly and consumes zero inference tokens.
    """
    agy_bin = find_agy_binary()
    if agy_bin is None:
        return {
            "installed": False,
            "authenticated": False,
            "tier": None,
            "agy_path": None,
            "message": "Antigravity CLI binary `agy` not found",
        }

    gemini_dir, sandbox_dir = _prepare_isolated_probe_dirs()
    cmd = [
        str(agy_bin),
        "acp",
        "--include-default-customizations=false",
        "--gemini-dir",
        str(gemini_dir),
        "--sandbox",
        "--stdio",
        "--disable-telemetry",
    ]
    popen_kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    proc: subprocess.Popen[str] | None = None
    msg_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
    sid = ""
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(sandbox_dir),
            env=_build_agy_clean_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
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
        deadline = time.monotonic() + max(timeout, 2.0)

        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": 1,
                        "clientCapabilities": {},
                        "clientInfo": {"name": DEFAULT_ACP_CLIENT_NAME, "version": DEFAULT_ACP_CLIENT_VERSION},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        _wait_rpc_response(msg_queue, 1, deadline)

        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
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
        sess_resp = _wait_rpc_response(msg_queue, 2, deadline)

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
                    json.dumps({"jsonrpc": "2.0", "id": 3, "method": "session/close", "params": {"sessionId": sid}})
                    + "\n"
                )
                proc.stdin.flush()
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")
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
            try:
                if proc.stdin:
                    proc.stdin.close()
            except OSError:
                logging.getLogger("monika.suppressed").debug("suppressed")
            if proc.poll() is None:
                _terminate_pid_tree(proc.pid)
        clean_sid = sid.strip()
        if clean_sid and "/" not in clean_sid and "\\" not in clean_sid and ".." not in clean_sid:
            cli_dir = gemini_dir / "antigravity-cli"
            for suffix in (".db", ".db-wal", ".db-shm"):
                try:
                    (cli_dir / "conversations" / f"{clean_sid}{suffix}").unlink(missing_ok=True)
                except OSError:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            shutil.rmtree(cli_dir / "brain" / clean_sid, ignore_errors=True)


def ensure_antigravity_bridge_running(proxy_url: str | None = None, wait_seconds: float = 12.0) -> bool:
    """
    Ensure the local ACP `antigravity_bridge_server.py` daemon is running and version-compatible.

    Protected by `cross_process_auth_lock` so concurrent daemon/startup probes do not race.
    Returns True if the bridge is reachable, version-matched (`2.0.0`), and authenticated.
    """
    try:
        target_base, _, hostname, port = _normalize_bridge_urls(proxy_url)
    except ValueError as exc:
        logger.error("[Antigravity] %s", exc)
        return False

    initial_health = check_antigravity_bridge_health(target_base, timeout=1.5)
    if initial_health.get("healthy"):
        return True

    if hostname not in _LOOPBACK_HOSTS:
        logger.warning(
            "[Antigravity] Non-local proxy %s is not healthy: %s", target_base, initial_health.get("message")
        )
        return False

    agy_binary = find_agy_binary()
    if agy_binary is None:
        logger.warning("[Antigravity] Official `agy` CLI binary not found; cannot launch bridge.")
        return False

    repo_root = Path(__file__).resolve().parents[4]

    sandbox_dir = get_antigravity_sandbox_dir()
    sandbox_dir.mkdir(parents=True, exist_ok=True)

    with cross_process_auth_lock("antigravity_bridge_spawn"):
        recheck = check_antigravity_bridge_health(target_base, timeout=1.5)
        if recheck.get("healthy"):
            return True

        if recheck.get("running"):
            if recheck.get("version") == BRIDGE_PROTOCOL_VERSION and not recheck.get("authenticated"):
                logger.warning(
                    "[Antigravity] Local bridge v%s is running but NOT authenticated. Run `agy acp --login` or `python -m monika.interfaces.cli.main auth login antigravity`.",
                    BRIDGE_PROTOCOL_VERSION,
                )
                return False

            logger.warning(
                "[Antigravity] Port %d hosts stale/degraded bridge (version=%s, transport=%s). Attempting tracked restart.",
                port,
                recheck.get("version"),
                recheck.get("transport"),
            )
            if _kill_tracked_bridge_pid(sandbox_dir):
                time.sleep(0.5)
            else:
                logger.error(
                    "[Antigravity] Existing process on %s has no tracked `.bridge.pid`; stop the stale process manually.",
                    target_base,
                )
                return False

        child_env = _build_bridge_process_env(port=port, agy_path=agy_binary)
        log_path = get_antigravity_run_dir() / "bridge.log"

        creation_flags = 0
        popen_kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
                subprocess, "DETACHED_PROCESS", 0x00000008
            )
            popen_kwargs["creationflags"] = creation_flags
        else:
            popen_kwargs["start_new_session"] = True

        try:
            with open(log_path, "ab") as log_file:
                subprocess.Popen(
                    [sys.executable, "-m", "monika.infrastructure.auth.acp_server"],
                    cwd=str(repo_root if repo_root.is_dir() else sandbox_dir),
                    env=child_env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=log_file,
                    **popen_kwargs,
                )
        except OSError as exc:
            logger.error("[Antigravity] Failed to spawn bridge server: %s", exc)
            return False

        deadline = time.monotonic() + max(wait_seconds, 1.0)
        while time.monotonic() < deadline:
            time.sleep(0.35)
            probe = check_antigravity_bridge_health(target_base, timeout=1.5)
            if probe.get("healthy"):
                logger.info(
                    "[Antigravity] ACP Bridge v%s ready at %s (tier=%s).",
                    probe.get("version"),
                    target_base,
                    probe.get("tier"),
                )
                return True
            if (
                probe.get("running")
                and probe.get("version") == BRIDGE_PROTOCOL_VERSION
                and not probe.get("authenticated")
            ):
                logger.warning(
                    "[Antigravity] ACP Bridge started but `agy` CLI session is not authenticated (tier=%s). Run `agy acp --login`.",
                    probe.get("tier"),
                )
                return False

    logger.error("[Antigravity] Timed out waiting for ACP bridge health at %s", target_base)
    return False
