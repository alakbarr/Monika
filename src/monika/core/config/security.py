"""
File: config/security.py
Security validation and environment mutation guards for Monika.
Prevents unauthorized modifications to critical system variables.
"""

from __future__ import annotations

import re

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
        "MONIKA_ENABLE_WEB_PTY",
        "DASHBOARD_API_KEY",
        "DASHBOARD_API_KEYS",
        "DASHBOARD_ELEVATE_PIN",
        "SETTINGS_PATH",
    }
)

MUTABLE_CREDENTIAL_ENV_KEYS: frozenset[str] = frozenset(
    {
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GROQ_API_KEY",
        "DEEPSEEK_API_KEY",
        "OPENROUTER_API_KEY",
        "NINEROUTER_API_KEY",
        "ZAI_API_KEY",
        "TAVILY_API_KEY",
        "TAVILY_API_KEYS",
        "BRAVE_API_KEY",
        "FINNHUB_API_KEY",
        "FRED_API_KEY",
        "ALPHA_VANTAGE_API_KEY",
        "POLYGON_API_KEY",
        "TWITTER_BEARER_TOKEN",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "TELEGRAM_ALLOWED_USERS",
        "DISCORD_WEBHOOK_URL",
        "NOTION_API_KEY",
        "MT5_ACCOUNT",
        "MT5_PASSWORD",
        "MT5_SERVER",
        "IBKR_HOST",
        "IBKR_PORT",
        "IBKR_CLIENT_ID",
        "TRADINGVIEW_WEBHOOK_SECRET",
    }
)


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
        or upper_key.endswith("_CLI_PATH")
        or (upper_key.startswith("MONIKA_") and upper_key.endswith("_DIR"))
    ):
        raise ValueError(f"Modifikasi variabel lingkungan '{key}' dilarang demi keamanan sistem.")


__all__ = [
    "BLOCKED_ENV_VARS",
    "MUTABLE_CREDENTIAL_ENV_KEYS",
    "NON_SENSITIVE_KEYS",
    "SENSITIVE_KEY_PATTERN",
    "is_sensitive_config_key",
    "validate_env_mutation",
]
