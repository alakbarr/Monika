# ==============================================================================
# File: infrastructure/auth/__init__.py
# ==============================================================================

"""
OAuth and Subscription Credential Management for Monika Trading Agent.
"""

from monika.infrastructure.auth.antigravity_bridge import (
    BRIDGE_PROTOCOL_VERSION,
    DEFAULT_ANTIGRAVITY_PROXY_URL,
    check_antigravity_bridge_health,
    ensure_antigravity_bridge_running,
    find_agy_binary,
    get_antigravity_bridge_token,
    get_antigravity_gemini_dir,
    get_antigravity_home,
    get_antigravity_sandbox_dir,
    is_antigravity_installed,
    is_antigravity_needed_in_settings,
    probe_agy_cli_auth_status,
)
from monika.infrastructure.auth.claude_oauth import (
    CLAUDE_OAUTH_CLIENT_ID,
    exchange_code_for_token,
    generate_pkce_pair,
    get_claude_authorization_url,
    get_claude_credentials_path,
    read_claude_code_credentials,
    refresh_claude_token,
    resolve_claude_access_token,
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

        flags["opencode"] = bool(vault.get_secret("OPENCODE_API_KEY") or get_oauth_tokens("opencode"))
    except Exception:
        pass
    try:
        flags["codex"] = flags["codex"] or bool(get_oauth_tokens("codex")) or Path(get_codex_cli_auth_path()).exists()
    except Exception:
        pass
    try:
        flags["claude_agent"] = bool(
            shutil.which("claude")
            or env_map.get("CLAUDE_CLI_PATH")
            or env_map.get("OPENCODE_CLAUDE_PATH")
            or Path(get_claude_credentials_path()).exists()
        )
    except Exception:
        pass
    return flags


__all__ = [
    "BRIDGE_PROTOCOL_VERSION",
    "CLAUDE_OAUTH_CLIENT_ID",
    "CODEX_OAUTH_CLIENT_ID",
    "CodexCredentials",
    "DEFAULT_ANTIGRAVITY_PROXY_URL",
    "DEFAULT_CODEX_BASE_URL",
    "async_refresh_codex_token",
    "async_resolve_codex_credentials",
    "check_antigravity_bridge_health",
    "clear_oauth_accounts",
    "decode_jwt_claims",
    "delete_oauth_account",
    "delete_oauth_tokens",
    "detect_subscription_provider_flags",
    "ensure_antigravity_bridge_running",
    "exchange_code_for_token",
    "exchange_codex_code",
    "extract_codex_account_id",
    "find_agy_binary",
    "generate_pkce_pair",
    "get_antigravity_bridge_token",
    "get_antigravity_gemini_dir",
    "get_antigravity_home",
    "get_antigravity_sandbox_dir",
    "get_claude_authorization_url",
    "get_claude_credentials_path",
    "get_codex_cli_auth_path",
    "get_oauth_accounts",
    "get_oauth_tokens",
    "get_token_expiry_timestamp",
    "is_antigravity_installed",
    "is_antigravity_needed_in_settings",
    "is_token_expiring",
    "list_authenticated_providers",
    "poll_codex_authorization",
    "probe_agy_cli_auth_status",
    "read_claude_code_credentials",
    "read_codex_cli_credentials",
    "refresh_claude_token",
    "refresh_codex_token",
    "request_codex_device_code",
    "resolve_claude_access_token",
    "resolve_codex_access_token",
    "resolve_codex_credentials",
    "save_oauth_account",
    "save_oauth_tokens",
]
