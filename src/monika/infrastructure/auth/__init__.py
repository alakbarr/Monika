# ==============================================================================
# File: infrastructure/auth/__init__.py
# ==============================================================================

"""
OAuth and Subscription Credential Management for Monika Trading Agent.
"""

from monika.infrastructure.auth.antigravity_bridge_launcher import (
    ensure_antigravity_bridge_running,
    probe_agy_cli_auth_status,
    stop_antigravity_bridge,
)
from monika.infrastructure.auth.antigravity_bridge import (
    BRIDGE_PROTOCOL_VERSION,
    DEFAULT_ANTIGRAVITY_PROXY_URL,
    check_antigravity_bridge_health,
    find_agy_binary,
    get_antigravity_bridge_token,
    get_antigravity_gemini_dir,
    get_antigravity_home,
    get_antigravity_run_dir,
    get_antigravity_sandbox_dir,
    is_antigravity_installed,
    is_antigravity_needed_in_settings,
)
from monika.infrastructure.auth.antigravity_profiles import (
    APP_DATA_DIR_NAME,
    clear_isolated_profile_tokens,
    ensure_isolated_profile_dir,
    prepare_profile_environment,
    resolve_profile_paths,
)
from monika.infrastructure.auth.codex_device_flow import (
    CODEX_OAUTH_CLIENT_ID,
    CodexCredentials,
    DEFAULT_CODEX_BASE_URL,
    async_refresh_codex_token,
    async_resolve_codex_credentials,
    exchange_codex_code,
    extract_codex_account_id,
    get_codex_cli_auth_path,
    poll_codex_authorization,
    read_codex_cli_credentials,
    refresh_codex_token,
    request_codex_device_code,
    resolve_codex_access_token,
    resolve_codex_credentials,
)
from monika.infrastructure.auth.oauth_store import (
    clear_oauth_accounts,
    cross_process_auth_lock,
    decode_jwt_claims,
    delete_oauth_account,
    delete_oauth_tokens,
    get_oauth_accounts,
    get_oauth_tokens,
    get_token_expiry_timestamp,
    is_token_expiring,
    list_authenticated_providers,
    save_oauth_account,
    save_oauth_tokens,
)


def detect_subscription_provider_flags(env: dict[str, str] | None = None) -> dict[str, bool]:
    """Probe OAuth stores and CLI credential files for subscription-backed LLM providers."""
    import os
    import shutil
    from pathlib import Path

    env_map = env if env is not None else os.environ
    flags = {"opencode": False, "codex": bool(env_map.get("CODEX_ACCESS_TOKEN")), "claude_agent": False}
    try:
        from monika.core.security.credential_vault import vault

        flags["opencode"] = bool(
            vault.get_secret("OPENCODE_API_KEY")
            or get_oauth_tokens("opencode")
            or shutil.which("opencode")
            or env_map.get("OPENCODE_CLI_PATH")
        )
    except Exception as exc:
        import logging as _logging

        _logging.getLogger(__name__).debug("OpenCode auth provider detection skipped: %s", exc)
    try:
        flags["codex"] = flags["codex"] or bool(get_oauth_tokens("codex")) or Path(get_codex_cli_auth_path()).exists()
    except Exception as exc:
        import logging as _logging

        _logging.getLogger(__name__).debug("Codex auth provider detection skipped: %s", exc)
    try:
        claude_creds_path = Path.home() / ".claude" / ".credentials.json"
        flags["claude_agent"] = bool(
            shutil.which("claude")
            or env_map.get("CLAUDE_CLI_PATH")
            or env_map.get("OPENCODE_CLAUDE_PATH")
            or claude_creds_path.exists()
        )
    except Exception as exc:
        import logging as _logging

        _logging.getLogger(__name__).debug("Claude Agent auth provider detection skipped: %s", exc)
    return flags


def probe_opencode_cli_readiness(timeout: float = 2.0) -> dict[str, object]:
    """Probe local OpenCode CLI binary and v2+ readiness without network calls."""
    from monika.infrastructure.providers.opencode.acp_sandbox import (
        find_opencode_binary,
        probe_opencode_cli_version,
    )

    binary = find_opencode_binary()
    if not binary:
        return {"binary": None, "version": None, "v2_ready": False}
    v2_ok, raw_ver = probe_opencode_cli_version(binary, timeout=timeout)
    return {"binary": binary, "version": raw_ver, "v2_ready": v2_ok}


__all__ = [
    "APP_DATA_DIR_NAME",
    "BRIDGE_PROTOCOL_VERSION",
    "CODEX_OAUTH_CLIENT_ID",
    "CodexCredentials",
    "DEFAULT_ANTIGRAVITY_PROXY_URL",
    "DEFAULT_CODEX_BASE_URL",
    "async_refresh_codex_token",
    "async_resolve_codex_credentials",
    "check_antigravity_bridge_health",
    "clear_isolated_profile_tokens",
    "clear_oauth_accounts",
    "cross_process_auth_lock",
    "decode_jwt_claims",
    "delete_oauth_account",
    "delete_oauth_tokens",
    "detect_subscription_provider_flags",
    "ensure_antigravity_bridge_running",
    "ensure_isolated_profile_dir",
    "exchange_codex_code",
    "extract_codex_account_id",
    "find_agy_binary",
    "get_antigravity_bridge_token",
    "get_antigravity_gemini_dir",
    "get_antigravity_home",
    "get_antigravity_run_dir",
    "get_antigravity_sandbox_dir",
    "get_codex_cli_auth_path",
    "get_oauth_accounts",
    "get_oauth_tokens",
    "get_token_expiry_timestamp",
    "is_antigravity_installed",
    "is_antigravity_needed_in_settings",
    "is_token_expiring",
    "list_authenticated_providers",
    "poll_codex_authorization",
    "prepare_profile_environment",
    "probe_agy_cli_auth_status",
    "probe_opencode_cli_readiness",
    "read_codex_cli_credentials",
    "refresh_codex_token",
    "request_codex_device_code",
    "resolve_codex_access_token",
    "resolve_codex_credentials",
    "resolve_profile_paths",
    "save_oauth_account",
    "save_oauth_tokens",
    "stop_antigravity_bridge",
]
