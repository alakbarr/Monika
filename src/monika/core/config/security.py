"""
File: config/security.py
Security validation and environment mutation guards for Monika.
Prevents unauthorized modifications to critical system variables.
"""

from typing import FrozenSet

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
    if upper_key in BLOCKED_ENV_VARS:
        raise ValueError(f"Modifikasi variabel lingkungan '{key}' dilarang demi keamanan sistem.")
