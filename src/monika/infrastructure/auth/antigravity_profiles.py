# ==============================================================================
# Package: monika.infrastructure.auth
# File: antigravity_profiles.py
# ==============================================================================

"""Isolated multi-profile storage, environment preparation, hygiene checks, and read-only SQLite outcome inspection."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from typing import Any, Callable
import uuid

from monika.core.config.antigravity_spec import (
    API_KEY_ENV_RE,
    FORBIDDEN_API_KEY_ENVS,
    AntigravityProfileConfig,
    validate_profile_id,
)
from monika.core.paths import atomic_write_text
from monika.core.security.credential_vault import vault
from monika.core.security.env_sanitizer import DANGEROUS_INJECTION_KEYS
from monika.core.security.http_auth import _restrict_file_permissions

logger = logging.getLogger("monika.antigravity_bridge")

APP_DATA_DIR_NAME = "antigravity-acp"
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_RETRY_DELAY_RE = re.compile(r'(?:retryDelay|quotaResetDelay)["\']?\s*[:=]\s*["\']?(\d+(?:\.\d+)?)s', re.IGNORECASE)
_RESET_IN_DB_RE = re.compile(r"resets\s+in\s+(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", re.IGNORECASE)
_MAX_HYGIENE_JSON_BYTES = 65_536


@dataclass(frozen=True)
class ProfilePaths:
    """Resolved isolated filesystem paths and cross-process lock key for an Antigravity profile."""

    profile_id: str
    profile_hash: str
    profile_root: Path
    app_data_dir_name: str
    app_data_dir: Path
    sandbox_dir: Path
    runtime_temp_root: Path
    lock_name: str


def resolve_profile_paths(profile_id: str, run_dir: Path | None = None) -> ProfilePaths:
    """Resolve deterministic, Windows MAX_PATH-safe isolated directories for `profile_id`."""
    from monika.infrastructure.auth.antigravity_bridge import get_antigravity_run_dir

    pid = validate_profile_id(profile_id)
    base_run = run_dir or get_antigravity_run_dir()
    digest = hashlib.sha256(pid.encode("utf-8")).hexdigest()
    profile_root = base_run / "profiles" / digest[:16]
    return ProfilePaths(
        profile_id=pid,
        profile_hash=digest,
        profile_root=profile_root,
        app_data_dir_name=APP_DATA_DIR_NAME,
        app_data_dir=profile_root / APP_DATA_DIR_NAME,
        sandbox_dir=base_run / "sandboxes" / digest[:12],
        runtime_temp_root=base_run / "agy-tmp" / digest[:12],
        lock_name=f"antigravity_profile_{digest[:16]}",
    )


def _is_symlink_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if callable(is_junction):
        try:
            return bool(is_junction(str(path)))
        except OSError:
            return False
    return False


def assert_safe_managed_path(path: Path, root: Path) -> None:
    """Verify `path` stays strictly inside `root` without symlinks or Windows NTFS junctions."""
    if _is_symlink_or_junction(root) or _is_symlink_or_junction(path):
        raise ValueError(f"Unsafe symlink or junction in Antigravity managed path: {path}")
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if not resolved_path.is_relative_to(resolved_root):
        raise ValueError(f"Antigravity managed path escapes root: {path}")


def harden_private_path(path: Path, *, is_dir: bool = False) -> None:
    """Restrict permissions on private Antigravity profile files and directories."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o700 if is_dir else 0o600)
        except OSError as exc:
            logger.debug("Unable to chmod profile path %s: %s", path, exc)
        return

    if not is_dir:
        _restrict_file_permissions(path)
        return

    username = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if username:
        try:
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{username}:(OI)(CI)F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
            )
        except Exception as exc:
            logger.debug("icacls hardening skipped for %s: %s", path, exc)


def verify_profile_hygiene(paths: ProfilePaths) -> None:
    """Fail closed if profile config contains unexpected hooks or MCP server definitions."""
    config_dir = paths.profile_root / "config"
    for filename in ("hooks.json", "mcp_config.json"):
        cfg_file = config_dir / filename
        if not cfg_file.exists():
            continue
        assert_safe_managed_path(cfg_file, paths.profile_root)
        if cfg_file.stat().st_size > _MAX_HYGIENE_JSON_BYTES:
            raise ValueError(f"Antigravity profile contains oversized {filename}")
        try:
            raw_text = cfg_file.read_text(encoding="utf-8")
            if not raw_text.strip():
                continue
            parsed = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Antigravity profile contains invalid {filename}: {exc}") from exc
        if isinstance(parsed, dict):
            has_entries = any(bool(v) for v in parsed.values())
        else:
            has_entries = bool(parsed)
        if has_entries:
            raise ValueError(f"Antigravity profile contains unauthorized {filename} entries")


def ensure_isolated_profile_dir(
    spec: AntigravityProfileConfig,
    paths: ProfilePaths,
    *,
    prune_existing: bool = False,
) -> Path:
    """Create isolated `--gemini-dir` & sandbox directories with fail-closed `settings.json`."""
    from monika.infrastructure.auth._antigravity_bridge_launcher import cleanup_ephemeral_session_artifacts

    for d in (paths.profile_root, paths.app_data_dir, paths.sandbox_dir, paths.runtime_temp_root):
        d.mkdir(parents=True, exist_ok=True)
        harden_private_path(d, is_dir=True)

    assert_safe_managed_path(paths.app_data_dir, paths.profile_root)

    payload: dict[str, Any] = {
        "auth": {"type": spec.auth_method},
        "agentMode": "default",
        "toolPermission": "request-review",
        "enableTerminalSandbox": True,
        "allowNonWorkspaceAccess": False,
        "includeDefaultCustomizations": False,
        "notifications": False,
    }
    if spec.auth_method in ("oauth-business", "agent-platform") and (spec.gcp_project or spec.gcp_location):
        gcp_cfg: dict[str, str] = {}
        if spec.gcp_project:
            gcp_cfg["project"] = spec.gcp_project
        if spec.gcp_location:
            gcp_cfg["location"] = spec.gcp_location
        payload["gcp"] = gcp_cfg

    settings_path = paths.app_data_dir / "settings.json"
    atomic_write_text(settings_path, json.dumps(payload, indent=2))
    harden_private_path(settings_path, is_dir=False)

    for doc_name in ("AGENTS.md", "GEMINI.md"):
        (paths.sandbox_dir / doc_name).unlink(missing_ok=True)

    if prune_existing:
        cleanup_ephemeral_session_artifacts(paths.profile_root)
    return paths.profile_root


def _resolve_profile_api_secret(api_key_env: str) -> str:
    cleaned = api_key_env.strip()
    if (
        not API_KEY_ENV_RE.fullmatch(cleaned)
        or cleaned in FORBIDDEN_API_KEY_ENVS
        or cleaned in DANGEROUS_INJECTION_KEYS
    ):
        raise PermissionError(f"Disallowed Antigravity api_key_env: {api_key_env!r}")
    secret = vault.get_secret(cleaned) or os.environ.get(cleaned) or ""
    secret = str(secret).strip()
    if not secret:
        raise PermissionError(f"Missing secret for Antigravity profile env '{cleaned}'")
    vault.register_secret(secret)
    return secret


def prepare_profile_environment(
    spec: AntigravityProfileConfig,
    paths: ProfilePaths,
    runtime_temp_dir: Path,
    *,
    for_cli_login: bool = False,
) -> dict[str, str]:
    """Build sanitized per-profile environment for `agy acp` subprocesses."""
    from monika.infrastructure.auth.antigravity_bridge import _build_agy_clean_env

    clean_env = _build_agy_clean_env()
    runtime_temp_dir.mkdir(parents=True, exist_ok=True)
    harden_private_path(runtime_temp_dir, is_dir=True)

    clean_env["GEMINI_HOME"] = str(paths.profile_root)
    clean_env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    clean_env["PYTHONUNBUFFERED"] = "1"
    if sys.platform == "win32":
        clean_env["TEMP"] = str(runtime_temp_dir)
        clean_env["TMP"] = str(runtime_temp_dir)
    else:
        clean_env["TMPDIR"] = str(runtime_temp_dir)

    if for_cli_login:
        for key in list(clean_env):
            if key.upper() in ("DISPLAY", "WAYLAND_DISPLAY"):
                clean_env.pop(key, None)

    if spec.auth_method == "oauth-personal":
        clean_env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
        clean_env["AGY_ACP_FORCE_FILE_STORAGE"] = "1"
        clean_env["SSH_CONNECTION"] = "127.0.0.1 0 127.0.0.1 0"
    elif spec.auth_method == "gemini-api-key":
        from monika.core.config.antigravity_spec import DEFAULT_ANTIGRAVITY_GEMINI_API_KEY_ENV

        key_env = spec.api_key_env or DEFAULT_ANTIGRAVITY_GEMINI_API_KEY_ENV
        clean_env["GEMINI_API_KEY"] = _resolve_profile_api_secret(key_env)
    elif spec.auth_method == "agent-platform" and spec.api_key_env:
        clean_env["GOOGLE_API_KEY"] = _resolve_profile_api_secret(spec.api_key_env)

    return clean_env


def retire_stale_runtime_temp_dirs(run_dir: Path) -> int:
    """Clean up leftover `agy-tmp` run directories when no live bridge holds them."""
    tmp_root = run_dir / "agy-tmp"
    if not tmp_root.is_dir():
        return 0
    cleaned = 0
    for pattern in ("*/run-*", "*/.old-*"):
        for entry in tmp_root.glob(pattern):
            if not entry.is_dir() or _is_symlink_or_junction(entry):
                continue
            target = entry
            if entry.name.startswith("run-"):
                renamed = entry.with_name(f".old-{entry.name[4:]}")
                try:
                    entry.rename(renamed)
                    target = renamed
                except OSError:
                    target = entry
            shutil.rmtree(target, ignore_errors=True)
            if not target.exists():
                cleaned += 1
    return cleaned


def clear_isolated_profile_tokens(paths: ProfilePaths) -> bool:
    """Remove isolated token files for `paths` without touching host OS keyring."""
    deleted = False
    for fname in ("antigravity-oauth-token", "acp_token.json"):
        tok_path = paths.app_data_dir / fname
        if tok_path.exists():
            assert_safe_managed_path(tok_path, paths.profile_root)
            tok_path.unlink(missing_ok=True)
            deleted = True
    return deleted


def _parse_db_retry_seconds(text: str, default_sec: int = 120) -> int:
    m = _RETRY_DELAY_RE.search(text)
    if m:
        return max(15, min(int(float(m.group(1))), 1800))
    rm = _RESET_IN_DB_RE.search(text)
    if rm:
        total = int(rm.group(1) or 0) * 3600 + int(rm.group(2) or 0) * 60 + int(rm.group(3) or 0)
        return max(30, min(total, 1800))
    return default_sec


def inspect_session_db_error(app_data_dir: Path, session_id: str) -> tuple[int, str, int | None] | None:
    """Inspect ephemeral `conversations/<sid>.db` read-only for silent upstream errors."""
    if not _SESSION_ID_RE.fullmatch(session_id or ""):
        return None
    db_path = app_data_dir / "conversations" / f"{session_id}.db"
    if not db_path.is_file():
        return None
    try:
        assert_safe_managed_path(db_path, app_data_dir)
    except ValueError:
        return None

    uri_base = db_path.resolve().as_uri()
    try:
        try:
            conn = sqlite3.connect(f"{uri_base}?mode=ro&immutable=1", uri=True, timeout=0.5)
        except sqlite3.Error:
            conn = sqlite3.connect(f"{uri_base}?mode=ro", uri=True, timeout=0.5)
    except sqlite3.Error:
        return None

    try:
        cur = conn.cursor()
        cur.execute("PRAGMA query_only = ON")
        cols = {row[1] for row in cur.execute("PRAGMA table_info(steps)").fetchall()}
        if "step_type" not in cols:
            return None
        reached_model = bool(cur.execute("SELECT 1 FROM steps WHERE step_type = 15 LIMIT 1").fetchone())
        err_row = cur.execute("SELECT * FROM steps WHERE step_type = 17 ORDER BY rowid DESC LIMIT 1").fetchone()
        if not err_row:
            return None
        parts: list[str] = []
        for col in err_row:
            if isinstance(col, bytes):
                parts.append(col.decode("utf-8", errors="replace"))
            elif isinstance(col, str):
                parts.append(col)
        text = " ".join(parts)
    except sqlite3.Error:
        return None
    finally:
        conn.close()

    if re.search(r"validation_required|verification\s+required", text, re.IGNORECASE):
        return 403, "403 unauthorized: Antigravity account VALIDATION_REQUIRED", None
    if "PERMISSION_DENIED" in text or "403" in text:
        return 403, "403 permission denied: Antigravity model_entitlement halted", None
    if "QUOTA_EXHAUSTED" in text or "RESOURCE_EXHAUSTED" in text or "429" in text:
        return 429, "429 rate limit: Antigravity upstream quota exhausted", _parse_db_retry_seconds(text)
    if "INVALID_THINKING_SIGNATURE" in text:
        return 502, "502 bad gateway: Antigravity invalid thinking signature", None
    if "404" in text or "NOT_FOUND" in text:
        if not reached_model:
            return 404, "404 model not found or unentitled", None
        return 502, "502 transient upstream 404", None
    if any(tok in text for tok in ("500", "502", "503", "504", "INTERNAL", "UNAVAILABLE")):
        return 502, "502 Antigravity upstream server error", None
    return None


def prepare_isolated_worker_spawn(
    profile: AntigravityProfileConfig,
    paths: ProfilePaths,
) -> tuple[Path, Path, dict[str, str], list[str], Path]:
    """Ensure isolated profile dirs, verify hygiene, and build sanitized worker env."""
    ensure_isolated_profile_dir(profile, paths)
    verify_profile_hygiene(paths)
    runtime_temp = paths.runtime_temp_root / f"run-{uuid.uuid4().hex[:8]}"
    clean_env = prepare_profile_environment(profile, paths, runtime_temp)
    return paths.profile_root, paths.sandbox_dir, clean_env, ["--app-data-dir", paths.app_data_dir_name], runtime_temp


def build_acp_worker_spawn_args(
    agy_bin: Path,
    gemini_dir: Path,
    app_dir_args: list[str],
) -> tuple[list[str], dict[str, Any]]:
    """Build deterministic `agy acp` command list and OS process-isolation kwargs."""
    cmd = [
        str(agy_bin),
        "acp",
        "--include-default-customizations=false",
        "--gemini-dir",
        str(gemini_dir),
        *app_dir_args,
        "--sandbox",
        "--stdio",
        "--process-per-session",
        "--disable-telemetry",
    ]
    popen_kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    else:
        popen_kwargs["start_new_session"] = True
    return cmd, popen_kwargs


def terminate_acp_subprocess(
    proc: subprocess.Popen[str] | None,
    runtime_temp: Path | None,
    kill_fn: Callable[[int], Any],
) -> None:
    """Terminate ACP worker subprocess (Windows kill-before-stdin-close) and remove temp dir."""
    if proc is not None:
        pid = proc.pid
        if sys.platform == "win32" and proc.poll() is None:
            kill_fn(pid)
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception as exc:
            logger.debug("Error closing ACP worker stdin: %s", exc)
        if proc.poll() is None:
            if sys.platform != "win32":
                kill_fn(pid)
            try:
                proc.wait(timeout=3)
            except Exception as exc:
                logger.debug("ACP worker wait interrupted after termination: %s", exc)
    if runtime_temp is not None:
        shutil.rmtree(runtime_temp, ignore_errors=True)


__all__ = [
    "APP_DATA_DIR_NAME",
    "ProfilePaths",
    "assert_safe_managed_path",
    "build_acp_worker_spawn_args",
    "clear_isolated_profile_tokens",
    "ensure_isolated_profile_dir",
    "harden_private_path",
    "inspect_session_db_error",
    "prepare_isolated_worker_spawn",
    "prepare_profile_environment",
    "resolve_profile_paths",
    "retire_stale_runtime_temp_dirs",
    "terminate_acp_subprocess",
    "verify_profile_hygiene",
]
