# ==============================================================================
# File: domain/market/direction.py
# ==============================================================================

"""
Market Direction Normalization Utility.
Enforces strict lowercase ('buy' | 'sell') representation across the entire system.
"""

from typing import Optional

_EXIT_DIRECTIONS = frozenset({"close", "exit", "flatten"})


def try_normalize_direction(direction: object) -> str | None:
    """
    Safely normalize trade direction to 'buy' or 'sell' without raising.
    Returns None for non-string or unrecognized inputs (fail-closed helper).
    """
    if not isinstance(direction, str):
        return None
    d = direction.strip().lower()
    if d in ("buy", "long"):
        return "buy"
    if d in ("sell", "short"):
        return "sell"
    return None


def is_exit_direction(direction: object) -> bool:
    """Return True only if direction explicitly requests closing/flattening an exposure."""
    if not isinstance(direction, str):
        return False
    return direction.strip().lower() in _EXIT_DIRECTIONS


def normalize_direction(direction: Optional[str]) -> str:
    """
    Normalize trade direction string to lowercase ('buy' or 'sell').
    Raises ValueError if input is invalid or cannot be recognized.
    """
    norm = try_normalize_direction(direction)
    if norm is None:
        raise ValueError(f"Invalid market direction: {direction!r}. Expected 'buy' or 'sell'.")
    return norm


def is_valid_direction(direction: Optional[str]) -> bool:
    """Check if direction is a valid trade direction without raising an exception."""
    return try_normalize_direction(direction) is not None
