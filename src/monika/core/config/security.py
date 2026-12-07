"""
File: config/security.py
Security validation and environment mutation guards for Monika.
Prevents unauthorized modifications to critical system variables.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from monika.core.config.credential_catalog import CREDENTIAL_SPEC_BY_KEY

SENSITIVE_KEY_PATTERN = re.compile(
    r"(^|_)("
    r"api_keys?|secret_keys?|secrets?|passwords?|credentials?|passwds?|"
    r"private_keys?|auth_tokens?|access_tokens?|refresh_tokens?|bearer_tokens?|tokens?|"
    r"passphrases?|webhook_urls?|webhooks?|signing_keys?|encryption_keys?|"
    r"database_urls?|db_urls?|conn_strs?|connection_strings?|bot_tokens?|chat_ids?"
    r")($|_)",
    re.IGNORECASE,
)

NON_SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "max_tokens",
        "token_limit",
        "max_output_tokens",
        "token_budget",
        "tokens",
        "prompt_tokens",
        "completion_tokens",
        "reasoning_tokens",
        "total_tokens",
        "tokens_per_second",
        "tps",
        "token_coalescing_ms",
        "max_token_budget",
        "api_key_env",
    }
)


def is_sensitive_config_key(key: str) -> bool:
    """Return True when a config or env key holds secret material rather than numeric/token budgets."""
    lowered = key.lower()
    if lowered in NON_SENSITIVE_KEYS or any(nsk in lowered for nsk in ("max_tokens", "token_budget", "tokens_per_")):
        return False
    return bool(SENSITIVE_KEY_PATTERN.search(key))


BLOCKED_ENV_VARS: frozenset[str] = frozenset(
    {
        "PATH",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "SHELL",
        "COMSPEC",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "DATABASE_URL",
        "MONIKA_WRITE_SAFE_ROOT",
        "MONIKA_VAULT_KEY",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "MONIKA_RUST_LIB_PATH",
        "PAPER_TRADING_MODE",
        "MT5_EXPECTED_TRADE_MODE",
        "MONIKA_ENABLE_WEB_PTY",
        "DASHBOARD_API_KEY",
        "DASHBOARD_API_KEYS",
        "DASHBOARD_ELEVATE_PIN",
        "SETTINGS_PATH",
        "MONIKA_ORDER_SIGNING_SECRET",
        "MONIKA_MANDATE_SECRET",
        "MONIKA_MANDATE_PREVIOUS_SECRET",
        "MONIKA_AUDIT_SECRET",
        "ACP_AUTH_TOKEN",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "OBSIDIAN_VAULT_PATH",
        "EXCEL_JOURNAL_PATH",
        "MT5_RPC_TLS_CA",
        "MT5_RPC_TLS_CERT",
        "MT5_RPC_TLS_KEY",
    }
)

MUTABLE_CREDENTIAL_ENV_KEYS: frozenset[str] = frozenset(CREDENTIAL_SPEC_BY_KEY.keys())

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


def validate_env_mutation(
    key: str,
    value: str | None = None,
    *,
    allow_bootstrap_vars: bool = False,
) -> None:
    """Validates whether an environment variable is safe to mutate via CLI/API.

    Raises:
        ValueError: If key is in the security blocked denylist (unless explicitly permitted
            for validated local CLI bootstrap variables like DATABASE_URL).
    """
    upper_key = key.upper()
    if upper_key == "DATABASE_URL" and allow_bootstrap_vars:
        if value is not None:
            clean_val = value.strip()
            if not (clean_val.startswith("sqlite+aiosqlite:///") or clean_val.startswith("postgresql+asyncpg://")):
                raise ValueError("DATABASE_URL must use 'sqlite+aiosqlite:///' or 'postgresql+asyncpg://' scheme.")
        return
    if (
        upper_key in BLOCKED_ENV_VARS
        or upper_key.endswith(("_CLI_PATH", "_BASE_URL", "_PROXY_URL", "_PROXY"))
        or (upper_key.startswith("MONIKA_") and upper_key.endswith("_DIR"))
    ):
        raise ValueError(f"Modifikasi variabel lingkungan '{key}' dilarang demi keamanan sistem.")


def validate_credential_value(key: str, value: str) -> None:
    """Validate format and SSRF/bounds invariants for allowlisted dashboard credential updates."""
    if _CONTROL_CHAR_RE.search(value):
        raise ValueError(f"Credential '{key}' cannot contain control characters.")
    spec = CREDENTIAL_SPEC_BY_KEY.get(key.upper())
    if spec is None:
        return
    if spec.allowed_url_hosts:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or parsed.username is not None
            or parsed.password is not None
            or host not in spec.allowed_url_hosts
            or not parsed.path
            or parsed.path == "/"
        ):
            hosts_display = ", ".join(spec.allowed_url_hosts)
            raise ValueError(f"'{key}' must be a valid https:// URL hosted on: {hosts_display}.")
    if key.upper() == "IBKR_PORT":
        try:
            port = int(value)
        except ValueError as exc:
            raise ValueError("IBKR_PORT must be an integer between 1 and 65535.") from exc
        if port < 1 or port > 65535:
            raise ValueError("IBKR_PORT must be an integer between 1 and 65535.")
    elif key.upper() == "IBKR_CLIENT_ID":
        try:
            client_id = int(value)
        except ValueError as exc:
            raise ValueError("IBKR_CLIENT_ID must be an integer between 0 and 999999.") from exc
        if client_id < 0 or client_id > 999999:
            raise ValueError("IBKR_CLIENT_ID must be an integer between 0 and 999999.")


__all__ = [
    "BLOCKED_ENV_VARS",
    "MUTABLE_CREDENTIAL_ENV_KEYS",
    "NON_SENSITIVE_KEYS",
    "SENSITIVE_KEY_PATTERN",
    "is_sensitive_config_key",
    "validate_credential_value",
    "validate_env_mutation",
]
