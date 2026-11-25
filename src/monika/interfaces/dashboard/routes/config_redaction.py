"""
Secret & Credential Redaction Helpers for Dashboard Config Routes.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

SENSITIVE_KEY_PATTERN = re.compile(
    r"(^|_)("
    r"api_keys?|secret_keys?|secrets?|passwords?|credentials?|passwds?|"
    r"private_keys?|auth_tokens?|access_tokens?|refresh_tokens?|bearer_tokens?|tokens?|"
    r"passphrases?|webhook_urls?|webhooks?|signing_keys?|encryption_keys?|"
    r"database_urls?|db_urls?|conn_strs?|connection_strings?|bot_tokens?|chat_ids?"
    r")($|_)",
    re.IGNORECASE,
)

NON_SENSITIVE_KEYS = {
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


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in NON_SENSITIVE_KEYS or any(nsk in lowered for nsk in ("max_tokens", "token_budget", "tokens_per_")):
        return False
    return bool(SENSITIVE_KEY_PATTERN.search(key))


def redact_string_secrets(text: str) -> str:
    try:
        from monika.core.security.log_redactor import redact_sensitive_text

        text = redact_sensitive_text(text)
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")
    try:
        from monika.core.security.credential_vault import vault

        text = vault.redact(text)
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")
    return text


def mask_sensitive_data(obj: Any, parent_key: Optional[str] = None) -> Any:
    """Recursively mask sensitive values (including plural keys and lists) with '********'."""
    if isinstance(obj, dict):
        masked: Dict[Any, Any] = {}
        for k, v in obj.items():
            key_str = k if isinstance(k, str) else None
            if key_str and not is_sensitive_key(key_str):
                masked[k] = mask_sensitive_data(v, parent_key=key_str)
            elif isinstance(v, (int, float, bool)):
                masked[k] = v
            elif key_str and is_sensitive_key(key_str):
                if isinstance(v, (dict, list)):
                    masked[k] = mask_sensitive_data(v, parent_key=key_str)
                elif v is None or (isinstance(v, str) and not v.strip()):
                    masked[k] = v
                else:
                    masked[k] = "********"
            else:
                masked[k] = mask_sensitive_data(v, parent_key=key_str)
        return masked
    if isinstance(obj, list):
        parent_sensitive = bool(parent_key and is_sensitive_key(parent_key))
        out_list = []
        for item in obj:
            if isinstance(item, (dict, list)):
                out_list.append(mask_sensitive_data(item, parent_key=parent_key))
            elif parent_sensitive and item is not None and not isinstance(item, bool):
                out_list.append(item if isinstance(item, str) and not item.strip() else "********")
            elif isinstance(item, str):
                out_list.append(redact_string_secrets(item))
            else:
                out_list.append(item)
        return out_list
    if isinstance(obj, str):
        if parent_key and is_sensitive_key(parent_key) and obj.strip():
            return "********"
        return redact_string_secrets(obj)
    return obj


def mask_yaml_text(text: str) -> str:
    """Mask sensitive key/value pairs and YAML list entries in raw YAML text."""
    if not text:
        return text

    kv_pattern = re.compile(r"^(\s*([\w\.\-_]+)\s*:\s*)(['\"]?)(.+?)\3(\s*(?:#.*)?)$")
    list_item_pattern = re.compile(r"^(\s*-\s*)(['\"]?)(.+?)\2(\s*(?:#.*)?)$")

    out_lines: list[str] = []
    sensitive_block_indent: Optional[int] = None
    for line in text.splitlines(keepends=True):
        line_ending = "\n" if line.endswith("\n") else ""
        stripped_line = line.rstrip("\r\n")
        raw_content = stripped_line.strip()
        indent = len(stripped_line) - len(stripped_line.lstrip(" "))

        if raw_content and not raw_content.startswith("#"):
            if (
                sensitive_block_indent is not None
                and indent <= sensitive_block_indent
                and not raw_content.startswith("-")
            ):
                sensitive_block_indent = None

        kv_match = kv_pattern.match(stripped_line)
        if kv_match:
            prefix, key_name, quote, val, comment = kv_match.groups()
            val_stripped = val.strip()
            if is_sensitive_key(key_name):
                if val_stripped:
                    if val_stripped.startswith("[") and val_stripped.endswith("]"):
                        out_lines.append(f"{prefix}[********]{comment}{line_ending}")
                    else:
                        out_lines.append(f"{prefix}{quote}********{quote}{comment}{line_ending}")
                    continue
                sensitive_block_indent = indent
                out_lines.append(line)
                continue
            out_lines.append(line)
            continue

        if sensitive_block_indent is not None and indent > sensitive_block_indent:
            list_match = list_item_pattern.match(stripped_line)
            if list_match:
                l_prefix, l_quote, l_val, l_comment = list_match.groups()
                if l_val.strip():
                    out_lines.append(f"{l_prefix}{l_quote}********{l_quote}{l_comment}{line_ending}")
                    continue

        header_match = re.match(r"^(\s*([\w\.\-_]+)\s*:\s*(?:#.*)?)$", stripped_line)
        if header_match:
            sensitive_block_indent = indent if is_sensitive_key(header_match.group(2)) else None

        out_lines.append(line)

    return redact_string_secrets("".join(out_lines))
