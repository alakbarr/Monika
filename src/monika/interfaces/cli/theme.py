# ==============================================================================
# File: src/monika/interfaces/cli/theme.py
# Description: Unified Monika Swiss Precision Theme Engine for CLI & Textual TUI
# ==============================================================================

"""Central theme definitions for Monika AI Trading Agent terminal interfaces."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, Optional

from rich import box
from rich.console import Console
from rich.theme import Theme

from monika.interfaces.cli.generated_tokens import (
    ANSI16_FALLBACKS,
    TOKEN_PALETTES,
    XTERM256_FALLBACKS,
)
from monika.interfaces.cli.theme_css import build_chat_css as build_chat_css, build_tui_css

_OBSIDIAN = TOKEN_PALETTES["obsidian"]
_ALABASTER = TOKEN_PALETTES["alabaster"]
_HIGH_CONTRAST = TOKEN_PALETTES["high_contrast"]

# Core semantic constants mapped to Monika Swiss Precision (Obsidian Dark default)
PHOSPHOR_AMBER = _OBSIDIAN["text/primary"]
BRASS = _OBSIDIAN["accent/primary"]
BULL_PROFIT = _OBSIDIAN["status/profit"]
BEAR_LOSS = _OBSIDIAN["status/loss"]
WARN_AMBER = _OBSIDIAN["status/warn"]
INFO_BLUE = _OBSIDIAN["status/info"]
MUTED = _OBSIDIAN["text/secondary"]
DIM = _OBSIDIAN["text/muted"]
PAPER = _OBSIDIAN["text/primary"]
CHARCOAL = _OBSIDIAN["surface/0"]
SURFACE = _OBSIDIAN["surface/1"]
SURFACE_RAISED = _OBSIDIAN["surface/2"]
BORDER = _OBSIDIAN["border/default"]

MONIKA_THEME = Theme(
    {
        "primary": PHOSPHOR_AMBER,
        "brass": BRASS,
        "profit": BULL_PROFIT,
        "loss": BEAR_LOSS,
        "warning": WARN_AMBER,
        "muted": MUTED,
        "dim": DIM,
        "paper": PAPER,
        "info": INFO_BLUE,
        "stamp.ok": f"bold {BULL_PROFIT}",
        "stamp.err": f"bold {BEAR_LOSS}",
        "stamp.warn": f"bold {WARN_AMBER}",
        "stamp.info": f"bold {INFO_BLUE}",
        "stamp.exec": f"bold {BRASS}",
    }
)


def get_ledger_box() -> box.Box:
    """Return box border style dynamically honoring MONIKA_ASCII_ONLY (UX-078)."""
    if os.environ.get("MONIKA_ASCII_ONLY", "").strip().lower() in ("1", "true", "yes"):
        return box.ASCII
    return box.ROUNDED


LEDGER_BOX: box.Box = (
    box.ASCII if os.environ.get("MONIKA_ASCII_ONLY", "").strip().lower() in ("1", "true", "yes") else box.ROUNDED
)


@dataclass
class ThemePack:
    """Semantic color token palette for CLI and Textual UI."""

    name: str = "swiss_precision"
    primary: str = _OBSIDIAN["text/primary"]
    accent: str = _OBSIDIAN["accent/primary"]
    profit: str = _OBSIDIAN["status/profit"]
    loss: str = _OBSIDIAN["status/loss"]
    warn: str = _OBSIDIAN["status/warn"]
    info: str = _OBSIDIAN["status/info"]
    muted: str = _OBSIDIAN["text/secondary"]
    dim: str = _OBSIDIAN["text/muted"]
    text: str = _OBSIDIAN["text/primary"]
    background: str = _OBSIDIAN["surface/0"]
    surface: str = _OBSIDIAN["surface/1"]
    surface_raised: str = _OBSIDIAN["surface/2"]
    surface_overlay: str = _OBSIDIAN["surface/3"]
    border_subtle: str = _OBSIDIAN["border/subtle"]
    border: str = _OBSIDIAN["border/default"]
    border_strong: str = _OBSIDIAN["border/strong"]
    profit_bg: str = _OBSIDIAN["status/profit_bg"]
    loss_bg: str = _OBSIDIAN["status/loss_bg"]
    warn_bg: str = _OBSIDIAN["status/warn_bg"]
    info_bg: str = _OBSIDIAN["status/info_bg"]
    stamp_ok_color: str = _OBSIDIAN["status/profit"]
    stamp_err_color: str = _OBSIDIAN["status/loss"]
    stamp_warn_color: str = _OBSIDIAN["status/warn"]
    stamp_exec_color: str = _OBSIDIAN["accent/primary"]
    step_running: str = _OBSIDIAN["status/info"]
    step_completed: str = _OBSIDIAN["status/profit"]
    step_failed: str = _OBSIDIAN["status/loss"]
    step_waiting: str = _OBSIDIAN["text/muted"]
    gauge_ok: str = _OBSIDIAN["status/profit"]
    gauge_warn: str = _OBSIDIAN["status/warn"]
    gauge_critical: str = _OBSIDIAN["status/loss"]

    @property
    def warning(self) -> str:
        """Alias for `warn` semantic token."""
        return self.warn


def _pack_from_mapping(
    name: str,
    m: dict[str, str],
    *,
    primary_override: str | None = None,
    background_override: str | None = None,
) -> ThemePack:
    return ThemePack(
        name=name,
        primary=primary_override or m["text/primary"],
        accent=m["accent/primary"],
        profit=m["status/profit"],
        loss=m["status/loss"],
        warn=m["status/warn"],
        info=m["status/info"],
        muted=m["text/secondary"],
        dim=m["text/muted"],
        text=m["text/primary"],
        background=background_override or m["surface/0"],
        surface=m["surface/1"],
        surface_raised=m["surface/2"],
        surface_overlay=m["surface/3"],
        border_subtle=m["border/subtle"],
        border=m["border/default"],
        border_strong=m["border/strong"],
        profit_bg=m["status/profit_bg"],
        loss_bg=m["status/loss_bg"],
        warn_bg=m["status/warn_bg"],
        info_bg=m["status/info_bg"],
        stamp_ok_color=m["status/profit"],
        stamp_err_color=m["status/loss"],
        stamp_warn_color=m["status/warn"],
        stamp_exec_color=m["accent/primary"],
        step_running=m["status/info"],
        step_completed=m["status/profit"],
        step_failed=m["status/loss"],
        step_waiting=m["text/muted"],
        gauge_ok=m["status/profit"],
        gauge_warn=m["status/warn"],
        gauge_critical=m["status/loss"],
    )


THEMES: Dict[str, ThemePack] = {
    "swiss_precision": _pack_from_mapping("swiss_precision", _OBSIDIAN),
    "retro_vintage": _pack_from_mapping("retro_vintage", _OBSIDIAN),
    "obsidian": _pack_from_mapping("obsidian", _OBSIDIAN),
    "swiss_precision_v5": _pack_from_mapping("swiss_precision_v5", _OBSIDIAN),
    "modern_dark": _pack_from_mapping(
        "modern_dark",
        _OBSIDIAN,
        primary_override=_OBSIDIAN["accent/primary"],
        background_override="#1A1715",
    ),
    "high_contrast": _pack_from_mapping("high_contrast", _HIGH_CONTRAST),
    "daylight": _pack_from_mapping("daylight", _ALABASTER),
    "alabaster": _pack_from_mapping("alabaster", _ALABASTER),
    "light": _pack_from_mapping("light", _ALABASTER),
    "no_color": ThemePack(
        name="no_color",
        primary="#FFFFFF",
        accent="#FFFFFF",
        profit="#FFFFFF",
        loss="#CCCCCC",
        warn="#CCCCCC",
        info="#FFFFFF",
        muted="#AAAAAA",
        dim="#888888",
        text="#FFFFFF",
        background="#000000",
        surface="#000000",
        surface_raised="#111111",
        surface_overlay="#111111",
        border_subtle="#444444",
        border="#FFFFFF",
        border_strong="#FFFFFF",
        profit_bg="#000000",
        loss_bg="#000000",
        warn_bg="#000000",
        info_bg="#000000",
        stamp_ok_color="#FFFFFF",
        stamp_err_color="#CCCCCC",
        stamp_warn_color="#CCCCCC",
        stamp_exec_color="#FFFFFF",
        step_running="#FFFFFF",
        step_completed="#FFFFFF",
        step_failed="#CCCCCC",
        step_waiting="#888888",
        gauge_ok="#FFFFFF",
        gauge_warn="#CCCCCC",
        gauge_critical="#CCCCCC",
    ),
}


def resolve_terminal_color_system(explicit: Optional[str] = None) -> str:
    """Detect active terminal color capability ('truecolor', '256', '16', or 'no_color')."""
    if os.environ.get("NO_COLOR"):
        return "no_color"
    mode = (explicit or os.environ.get("MONIKA_COLOR_SYSTEM") or "").strip().lower()
    if mode in ("no_color", "none", "monochrome"):
        return "no_color"
    if mode in ("256", "256color", "xterm-256color"):
        return "256"
    if mode in ("16", "16color", "ansi", "standard"):
        return "16"
    if mode in ("truecolor", "24bit"):
        return "truecolor"

    colorterm = os.environ.get("COLORTERM", "").strip().lower()
    if colorterm in ("truecolor", "24bit"):
        return "truecolor"
    term = os.environ.get("TERM", "").strip().lower()
    if "256color" in term:
        return "256"
    if term in ("ansi", "vt100", "vt220", "xterm", "linux", "dumb"):
        return "16"
    return "truecolor"


def get_theme(name: Optional[str] = None, *, color_system: Optional[str] = None) -> ThemePack:
    """Retrieve ThemePack by name; defaults to swiss_precision (Obsidian); honors NO_COLOR and color_system."""
    if os.environ.get("NO_COLOR") or color_system == "no_color":
        return THEMES["no_color"]
    theme_key = name or os.environ.get("MONIKA_THEME")
    if not theme_key:
        base_pack = THEMES["swiss_precision"]
    else:
        normalized = theme_key.strip().lower().replace("-", "_")
        base_pack = THEMES.get(normalized, THEMES["swiss_precision"])

    raw_system = color_system if color_system is not None else os.environ.get("MONIKA_COLOR_SYSTEM", "")
    active_system = resolve_terminal_color_system(raw_system) if str(raw_system).strip() else ""
    if active_system == "no_color":
        return THEMES["no_color"]
    if active_system in ("256", "16"):
        palette_key = (
            "alabaster"
            if base_pack.name in ("daylight", "alabaster", "light")
            else ("high_contrast" if base_pack.name == "high_contrast" else "obsidian")
        )
        fallback_table = XTERM256_FALLBACKS[palette_key] if active_system == "256" else ANSI16_FALLBACKS[palette_key]
        return _pack_from_mapping(base_pack.name, fallback_table)

    return base_pack


_CONSOLE_CACHE: dict[tuple[bool, bool, str], Console] = {}
_ERR_CONSOLE_CACHE: dict[tuple[bool, bool, str], Console] = {}


def reset_console() -> None:
    """Clear cached Rich Console instances (useful for tests after env changes)."""
    _CONSOLE_CACHE.clear()
    _ERR_CONSOLE_CACHE.clear()


def _console_flags() -> tuple[bool, bool, str]:
    no_color = bool(os.environ.get("NO_COLOR"))
    force_color = (not no_color) and bool(os.environ.get("FORCE_COLOR"))
    theme_name = os.environ.get("MONIKA_THEME", "obsidian")
    return no_color, force_color, theme_name


def get_console() -> Console:
    """Return a cached Rich Console preconfigured with Monika's unified Swiss Precision theme."""
    key = _console_flags()
    if key not in _CONSOLE_CACHE:
        no_color, force_color, _ = key
        _CONSOLE_CACHE[key] = Console(theme=MONIKA_THEME, no_color=no_color, force_terminal=force_color or None)
    return _CONSOLE_CACHE[key]


def get_err_console() -> Console:
    """Return a cached stderr Rich Console for diagnostics, warnings, and errors."""
    key = _console_flags()
    if key not in _ERR_CONSOLE_CACHE:
        no_color, force_color, _ = key
        _ERR_CONSOLE_CACHE[key] = Console(
            stderr=True, theme=MONIKA_THEME, no_color=no_color, force_terminal=force_color or None
        )
    return _ERR_CONSOLE_CACHE[key]


def stamp_ok(text: str = "OK") -> str:
    return f"[bold {BULL_PROFIT}]\\[{text}][/]"


def stamp_err(text: str = "FAILED") -> str:
    return f"[bold {BEAR_LOSS}]\\[{text}][/]"


def stamp_warn(text: str = "WARNING") -> str:
    return f"[bold {WARN_AMBER}]\\[{text}][/]"


def stamp_info(text: str = "INFO") -> str:
    return f"[bold {INFO_BLUE}]\\[{text}][/]"


def stamp_exec(text: str = "EXECUTE") -> str:
    return f"[bold {BRASS}]\\[{text}][/]"


def get_textual_css(theme_name: Optional[str] = None) -> str:
    """Return theme-aware Textual CSS for given theme name or active theme (UX-040, UX-075)."""
    return build_tui_css(get_theme(theme_name))


TUI_CSS: str = build_tui_css()


def persist_theme_to_settings(theme_name: str, config_path: Optional[str] = None) -> bool:
    """Atomically persist the selected theme name into settings.yaml under ui.theme (comment-preserving)."""
    norm_name = theme_name.strip().lower().replace("-", "_")
    if norm_name not in THEMES:
        return False

    from monika.core.paths import resolve_config_path

    candidates = [
        config_path,
        os.getenv("SETTINGS_PATH"),
        str(resolve_config_path("settings.yaml")),
    ]
    target_path = None
    for c in candidates:
        if c and os.path.exists(c):
            target_path = os.path.abspath(c)
            break

    if not target_path:
        return False

    try:
        from monika.core.config.atomic_writer import AtomicConfigWriter

        AtomicConfigWriter.update_in_place(target_path, {"ui": {"theme": norm_name}})
        return True
    except Exception:
        return False
