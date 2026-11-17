# ==============================================================================
# File: src/monika/interfaces/cli/formatters.py
# Description: Canonical Cross-Language Data Formatters for Monika TUI & CLI
# ==============================================================================

"""Canonical formatting utilities for Monika TUI & CLI.

Maintains 100% output parity with `frontend/src/lib/formatters.ts` as verified
against `tests/fixtures/format_cases.json`.
"""

from __future__ import annotations

import math
import os
from datetime import UTC, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from monika.interfaces.cli.generated_tokens import SHARED_GLYPHS

TWO_DECIMAL_INSTRUMENT_TOKENS: tuple[str, ...] = (
    "JPY",
    "XAU",
    "XAG",
    "BTC",
    "ETH",
    "XTI",
    "XBR",
    "US30",
    "NAS",
    "SPX",
    "DE40",
    "UK100",
    "DXY",
    "VIX",
)


def is_ascii_only() -> bool:
    """Return True when ASCII-only fallback is requested via env or locale."""
    return os.environ.get("MONIKA_ASCII_ONLY", "").strip().lower() in ("1", "true", "yes")


def glyph(key: str, *, ascii_only: bool | None = None) -> str:
    """Return the canonical semantic glyph (Unicode or ASCII fallback)."""
    use_ascii = is_ascii_only() if ascii_only is None else ascii_only
    entry = SHARED_GLYPHS.get(key)
    if not entry:
        return ""
    return entry["ascii"] if use_ascii else entry["unicode"]


def _safe_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool) or raw == "":
        return None
    try:
        val = float(raw)
    except TypeError, ValueError:
        return None
    if not math.isfinite(val):
        return None
    return val


def _round_half_up(val: float, decimals: int) -> Decimal:
    quant = Decimal(10) ** (-decimals) if decimals > 0 else Decimal(1)
    return Decimal(str(val)).quantize(quant, rounding=ROUND_HALF_UP)


def _is_two_decimal_instrument(symbol: str | None, abs_val: float) -> bool:
    if abs_val >= 100.0:
        return True
    if not symbol:
        return False
    upper = symbol.upper()
    return any(tok in upper for tok in TWO_DECIMAL_INSTRUMENT_TOKENS)


def fmt_usd(
    raw: Any,
    signed: bool = False,
    decimals: int = 2,
    *,
    ascii_only: bool | None = None,
) -> str:
    """Format USD currency with sign before '$' (+$1,234.56 / −$25.50 / $0.00)."""
    val = _safe_float(raw)
    if val is None:
        return "-" if (ascii_only if ascii_only is not None else is_ascii_only()) else "—"
    threshold = 0.5 * (10.0 ** (-decimals))
    if abs(val) < threshold:
        return f"${0.0:.{decimals}f}"
    rounded = _round_half_up(abs(val), decimals)
    formatted = f"${rounded:,.{decimals}f}"
    if val < 0:
        minus = "-" if (ascii_only if ascii_only is not None else is_ascii_only()) else "−"
        return f"{minus}{formatted}"
    return f"+{formatted}" if signed else formatted


def fmt_pct(
    raw: Any,
    signed: bool = False,
    decimals: int = 2,
    *,
    ascii_only: bool | None = None,
) -> str:
    """Format percentage (+1.25% / −0.45% / 0.00%)."""
    val = _safe_float(raw)
    if val is None:
        return "-" if (ascii_only if ascii_only is not None else is_ascii_only()) else "—"
    threshold = 0.5 * (10.0 ** (-decimals))
    if abs(val) < threshold:
        return f"{0.0:.{decimals}f}%"
    rounded = _round_half_up(abs(val), decimals)
    if val < 0:
        minus = "-" if (ascii_only if ascii_only is not None else is_ascii_only()) else "−"
        return f"{minus}{rounded:.{decimals}f}%"
    prefix = "+" if signed and val > 0 else ""
    return f"{prefix}{rounded:.{decimals}f}%"


def fmt_price(
    raw: Any,
    symbol: str | None = None,
    *,
    ascii_only: bool | None = None,
) -> str:
    """Format instrument price using symbol-aware decimal precision (2 vs 5 decimals)."""
    val = _safe_float(raw)
    if val is None:
        return "-" if (ascii_only if ascii_only is not None else is_ascii_only()) else "—"
    decimals = 2 if _is_two_decimal_instrument(symbol, abs(val)) else 5
    rounded = _round_half_up(val, decimals)
    return f"{rounded:,.{decimals}f}"


def fmt_lots(raw: Any, *, ascii_only: bool | None = None) -> str:
    """Format trade volume in lots to 2 decimal places."""
    val = _safe_float(raw)
    if val is None:
        return "-" if (ascii_only if ascii_only is not None else is_ascii_only()) else "—"
    rounded = _round_half_up(val, 2)
    return f"{rounded:.2f}"


def fmt_num(
    raw: Any,
    decimals: int = 2,
    *,
    ascii_only: bool | None = None,
) -> str:
    """Format numeric value with thousands separators and configurable decimals."""
    val = _safe_float(raw)
    if val is None:
        return "-" if (ascii_only if ascii_only is not None else is_ascii_only()) else "—"
    rounded = _round_half_up(val, decimals)
    return f"{rounded:,.{decimals}f}"


def fmt_compact(raw: Any, *, ascii_only: bool | None = None) -> str:
    """Format large numbers into compact K/M/B representation."""
    val = _safe_float(raw)
    if val is None:
        return "-" if (ascii_only if ascii_only is not None else is_ascii_only()) else "—"
    abs_val = abs(val)
    minus = "-" if (ascii_only if ascii_only is not None else is_ascii_only()) else "−"
    sign = minus if val < 0 else ""
    if abs_val >= 1_000_000_000:
        return f"{sign}{abs_val / 1_000_000_000:.1f}B"
    if abs_val >= 1_000_000:
        return f"{sign}{abs_val / 1_000_000:.1f}M"
    if abs_val >= 1_000:
        return f"{sign}{abs_val / 1_000:.1f}K"
    return f"{sign}{abs_val:.0f}"


def fmt_side(side: str | None, *, ascii_only: bool | None = None) -> str:
    """Format trade side with directional glyphs ('▲ BUY' / '▼ SELL').

    Preserves directional hierarchy even when NO_COLOR=1 (UX-076).
    Falls back to '^ BUY' / 'v SELL' when MONIKA_ASCII_ONLY=1.
    """
    if not side:
        return "-" if (ascii_only if ascii_only is not None else is_ascii_only()) else "—"
    norm = str(side).strip().upper()
    use_ascii = (
        ascii_only
        if ascii_only is not None
        else (os.environ.get("MONIKA_ASCII_ONLY", "").strip().lower() in ("1", "true", "yes"))
    )
    if norm in ("BUY", "LONG", "B", "1"):
        return "^ BUY" if use_ascii else "▲ BUY"
    if norm in ("SELL", "SHORT", "S", "-1"):
        return "v SELL" if use_ascii else "▼ SELL"
    return norm


def fmt_utc(raw: str | datetime | None, *, include_date: bool = False) -> str:
    """Format ISO timestamp or datetime into canonical UTC string."""
    if not raw:
        return "—"
    try:
        if isinstance(raw, datetime):
            dt = raw.astimezone(UTC) if raw.tzinfo else raw.replace(tzinfo=UTC)
        else:
            iso = str(raw).strip()
            if iso.endswith("Z"):
                iso = iso[:-1] + "+00:00"
            dt = datetime.fromisoformat(iso)
            dt = dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
        if include_date:
            return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
        return dt.strftime("%H:%M:%S UTC")
    except ValueError, TypeError:
        return str(raw)[:19]


def rich_escape_brackets(text: str) -> str:
    """Escape opening square brackets safely so Rich markup never strips '[NOMINAL]' tags."""
    import re

    if text is None:
        return ""
    return re.sub(r"(\\*)\[", lambda m: (m.group(1) * 2) + r"\[", str(text))
