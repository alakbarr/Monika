"""
Secret & Credential Redaction Helpers for Dashboard Config Routes.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Optional

from monika.core.config.security import (
    NON_SENSITIVE_KEYS as _CORE_NON_SENSITIVE_KEYS,
    SENSITIVE_KEY_PATTERN as SENSITIVE_KEY_PATTERN,
    is_sensitive_config_key,
)

NON_SENSITIVE_KEYS = set(_CORE_NON_SENSITIVE_KEYS)
logger = logging.getLogger(__name__)


def is_sensitive_key(key: str) -> bool:
    return is_sensitive_config_key(key)


def redact_string_secrets(text: str) -> str:
    try:
        from monika.core.security.log_redactor import redact_sensitive_text

        text = redact_sensitive_text(text)
    except Exception as exc:
        logger.debug("Log redactor text pass skipped: %s", exc)
    try:
        from monika.core.security.credential_vault import vault

        text = vault.redact(text)
    except Exception as exc:
        logger.debug("Vault text redaction pass skipped: %s", exc)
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
