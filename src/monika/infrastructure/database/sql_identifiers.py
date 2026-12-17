# ==============================================================================
# File: infrastructure/database/sql_identifiers.py
# ==============================================================================

"""Strict SQL identifier validation and quoting helpers for dynamic DDL/introspection."""

from __future__ import annotations

import re
from typing import Optional

_SQL_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


def validate_sql_identifier(
    identifier: str,
    *,
    allowed: Optional[frozenset[str]] = None,
) -> str:
    """Validate that `identifier` is a safe unquoted SQL identifier.

    Raises ValueError on empty, overlong, non-identifier, or non-allowlisted strings.
    """
    if not isinstance(identifier, str):
        raise ValueError("SQL identifier must be a string.")
    cleaned = identifier.strip()
    if cleaned != identifier or not _SQL_IDENTIFIER_RE.fullmatch(cleaned):
        raise ValueError(f"Unsafe SQL identifier rejected: {identifier!r}")
    if allowed is not None and cleaned not in allowed:
        raise ValueError(f"SQL identifier {cleaned!r} is not in the permitted allowlist.")
    return cleaned


def quote_sql_identifier(
    identifier: str,
    *,
    allowed: Optional[frozenset[str]] = None,
) -> str:
    """Validate and safely double-quote an ANSI SQL identifier."""
    valid = validate_sql_identifier(identifier, allowed=allowed)
    return f'"{valid}"'


__all__ = ["quote_sql_identifier", "validate_sql_identifier"]
