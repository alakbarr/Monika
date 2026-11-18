# ==============================================================================
# Package: monika.core.security
# File: env_sanitizer.py
# Description: Subprocess Environment Sanitizer & Credential Leakage Shield
# ==============================================================================

"""
Strict environment variable scrubbing for programmatic tool execution and subprocesses.
Guarantees that broker passwords, database connections, and API keys are never leaked
into user-facing script runners or arbitrary code execution environments.
"""

from __future__ import annotations

import logging
import os
from typing import Dict, Iterable, Optional

logger = logging.getLogger("TradingAgent.Core.Security.EnvSanitizer")

# Loader/injection variables that must never be inherited silently
DANGEROUS_INJECTION_KEYS = frozenset(
    {
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "LD_AUDIT",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "DYLD_FRAMEWORK_PATH",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "NODE_OPTIONS",
        "PERL5OPT",
        "RUBYOPT",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "FTP_PROXY",
    }
)

# Patterns to strictly purge from child process environments unless explicitly allowlisted
SENSITIVE_PATTERNS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "AUTH",
    "DSN",
    "WEBHOOK",
    "CREDS",
    "BEARER",
    "APIKEY",
    "DATABASE",
    "POSTGRES",
    "MT5",
    "TELEGRAM",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONSTARTUP",
    "REDIS",
    "RABBITMQ",
    "MONGO",
    "BROKER",
    "LOGIN",
    "ACCOUNT",
    "PRIVATE",
    "CERT",
)

# Strict allowlist of essential OS system environment variables permitted to pass through
SAFE_SYSTEM_KEYS = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "OS",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "USERPROFILE",
        "USERNAME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "COLORTERM",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "PYTHONNOUSERSITE",
        "LOCALAPPDATA",
        "APPDATA",
        "PROGRAMDATA",
        "COMMONPROGRAMFILES",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "PUBLIC",
        "VIRTUAL_ENV",
        "CONDA_DEFAULT_ENV",
        "XDG_RUNTIME_DIR",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
    }
)


def get_sanitized_environment(
    base_env: Optional[Dict[str, str]] = None,
    *,
    allowed_keys: Iterable[str] = (),
) -> Dict[str, str]:
    """
    Produce a strictly allowlisted environment dictionary for child process execution.
    Permits only SAFE_SYSTEM_KEYS and caller-specified `allowed_keys` while blocking
    secrets and dynamic-loader/proxy injection variables.
    """
    source = base_env if base_env is not None else os.environ
    explicit_exact = set(allowed_keys)
    explicit_upper = {k.upper() for k in explicit_exact}
    sanitized: Dict[str, str] = {}

    for k, v in source.items():
        k_upper = k.upper()
        if k in explicit_exact or k_upper in explicit_upper:
            if k_upper not in DANGEROUS_INJECTION_KEYS:
                sanitized[k] = v
            continue

        if k_upper in SAFE_SYSTEM_KEYS and not any(pat in k_upper for pat in SENSITIVE_PATTERNS):
            sanitized[k] = v

    return sanitized


# Alias for backward compatibility
sanitize_environment = get_sanitized_environment
