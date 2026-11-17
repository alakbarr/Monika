# ==============================================================================
# File: src/monika/interfaces/cli/sparklines.py
# Description: Terminal Braille Sparklines & Gauge Renderers (with ASCII Fallback)
# ==============================================================================

"""Terminal charting utilities for Monika AI Trading Agent.

Pure Python braille sparklines and bar gauges with zero third-party dependencies.
Renders PnL trends, VIX curves, equity trajectories, and context window gauges,
with automatic ASCII fallback when `MONIKA_ASCII_ONLY=1` is set.
"""

from __future__ import annotations

import math
import os
from typing import Any, List, Optional, Sequence, Tuple

BRAILLE_BASE = 0x2800
# (left_dot, right_dot) for rows from top (row 3) down to bottom (row 0)
BRAILLE_DOTS: Tuple[Tuple[int, int], ...] = (
    (0x01, 0x08),  # Row 3 (top)
    (0x02, 0x10),  # Row 2
    (0x04, 0x20),  # Row 1
    (0x40, 0x80),  # Row 0 (bottom)
)

ASCII_SPARK_RAMP = "._-=+*#%"


def _use_ascii(explicit: Optional[bool]) -> bool:
    if explicit is not None:
        return explicit
    env_val = os.environ.get("MONIKA_ASCII_ONLY", "").strip().lower()
    if env_val in ("1", "true", "yes", "on"):
        return True
    if env_val in ("0", "false", "no", "off"):
        return False
    return False


def braille_sparkline(
    values: Sequence[float],
    width: int = 20,
    *,
    ascii_only: Optional[bool] = None,
) -> str:
    """Render values as a braille sparkline (or ASCII ramp when ascii_only=True)."""
    if width <= 0:
        return ""
    use_ascii = _use_ascii(ascii_only)
    empty_char = "." if use_ascii else chr(BRAILLE_BASE)
    if not values:
        return empty_char * width

    clean_vals: List[float] = []
    for v in values:
        try:
            fv = float(v)
            if math.isfinite(fv):
                clean_vals.append(fv)
        except ValueError, TypeError:
            continue

    if not clean_vals:
        return empty_char * width

    window_vals = clean_vals[-width:] if use_ascii else clean_vals[-(width * 2) :]
    mn, mx = min(window_vals), max(window_vals)
    # Prevent float('inf') overflow on extreme finite ranges (e.g. [-1e308, 1e308])
    half_mn, half_mx = mn * 0.5, mx * 0.5
    half_rng = half_mx - half_mn
    if not math.isfinite(half_rng) or half_rng <= 0.0:
        half_rng = 0.5

    def _norm_ratio(v: float) -> float:
        r = ((v * 0.5) - half_mn) / half_rng
        if not math.isfinite(r):
            return 0.0
        return max(0.0, min(1.0, r))

    if use_ascii:
        norm_ascii = [int(_norm_ratio(v) * (len(ASCII_SPARK_RAMP) - 0.01)) for v in window_vals]
        if len(norm_ascii) < width:
            norm_ascii = [0] * (width - len(norm_ascii)) + norm_ascii
        return "".join(ASCII_SPARK_RAMP[max(0, min(len(ASCII_SPARK_RAMP) - 1, idx))] for idx in norm_ascii)

    target = width * 2
    norm = [int(_norm_ratio(v) * 3.99) for v in window_vals]

    if len(norm) < target:
        norm = [0] * (target - len(norm)) + norm

    chars: List[str] = []
    for i in range(0, len(norm), 2):
        left = norm[i]
        right = norm[i + 1] if i + 1 < len(norm) else 0
        code = BRAILLE_BASE
        for row in range(4):
            if row <= left:
                code |= BRAILLE_DOTS[3 - row][0]
            if row <= right:
                code |= BRAILLE_DOTS[3 - row][1]
        chars.append(chr(code))

    return "".join(chars)


def bar_gauge(
    value: float,
    max_val: float,
    width: int = 20,
    thresholds: Tuple[float, float] = (0.5, 0.8),
    colors: Optional[Tuple[str, str, str]] = None,
    theme: Optional[Any] = None,
    *,
    ascii_only: Optional[bool] = None,
) -> Tuple[str, str]:
    """Render a horizontal text bar gauge with threshold-based coloring."""
    if colors is None:
        if (
            theme is not None
            and hasattr(theme, "gauge_ok")
            and hasattr(theme, "gauge_warn")
            and hasattr(theme, "gauge_critical")
        ):
            colors = (theme.gauge_ok, theme.gauge_warn, theme.gauge_critical)
        elif theme is not None and hasattr(theme, "green") and hasattr(theme, "yellow") and hasattr(theme, "red"):
            colors = (theme.green, theme.yellow, theme.red)
        else:
            colors = ("#2D5A27", "#C49A45", "#8B261E")

    if width <= 0:
        return "", colors[0]

    try:
        fval = float(value)
        fmax = float(max_val)
        if not math.isfinite(fval) or not math.isfinite(fmax) or fmax <= 0:
            ratio = 0.0
        else:
            ratio = min(max(fval / fmax, 0.0), 1.0)
    except ValueError, TypeError:
        ratio = 0.0

    filled = int(round(ratio * width))
    filled = max(0, min(width, filled))
    use_ascii = _use_ascii(ascii_only)
    fill_ch, empty_ch = ("#", "-") if use_ascii else ("█", "░")
    bar = fill_ch * filled + empty_ch * (width - filled)

    if ratio < thresholds[0]:
        color = colors[0]
    elif ratio < thresholds[1]:
        color = colors[1]
    else:
        color = colors[2]

    return bar, color
