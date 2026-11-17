# ==============================================================================
# File: src/monika/interfaces/cli/theme.py
# Description: Unified Monika Swiss Precision Theme Engine for CLI & Textual TUI
# ==============================================================================

"""Central theme definitions for Monika AI Trading Agent terminal interfaces.

Powered by the single-source design token system (`design/tokens/monika-tokens.json`
-> `src/monika/interfaces/cli/generated_tokens.py`), ensuring 100% visual identity,
color palette, and contrast parity with the React 19 Web Dashboard.

Supports:
- Truecolor hex palettes (`obsidian` dark default, `alabaster` light, `high_contrast`)
- Legacy preset aliases (`retro_vintage` -> Obsidian, `modern_dark` -> Obsidian, `daylight` -> Alabaster)
- Automatic CIELAB perceptual nearest-neighbor fallbacks for 256-color and 16-color terminals
- Strict `NO_COLOR` compliance (https://no-color.org/)
"""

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


# Clean single-line architectural border replacing legacy double brass box
LEDGER_BOX: box.Box = (
    box.ASCII if os.environ.get("MONIKA_ASCII_ONLY", "").strip().lower() in ("1", "true", "yes") else box.ROUNDED
)


@dataclass
class ThemePack:
    """Semantic color token palette for CLI and Textual UI."""

    name: str = "retro_vintage"
    # Core brand & state colors
    primary: str = _OBSIDIAN["text/primary"]
    accent: str = _OBSIDIAN["accent/primary"]
    profit: str = _OBSIDIAN["status/profit"]
    loss: str = _OBSIDIAN["status/loss"]
    warn: str = _OBSIDIAN["status/warn"]
    info: str = _OBSIDIAN["status/info"]
    muted: str = _OBSIDIAN["text/secondary"]
    dim: str = _OBSIDIAN["text/muted"]
    text: str = _OBSIDIAN["text/primary"]
    # Layered surfaces & structure
    background: str = _OBSIDIAN["surface/0"]
    surface: str = _OBSIDIAN["surface/1"]
    surface_raised: str = _OBSIDIAN["surface/2"]
    surface_overlay: str = _OBSIDIAN["surface/3"]
    border_subtle: str = _OBSIDIAN["border/subtle"]
    border: str = _OBSIDIAN["border/default"]
    border_strong: str = _OBSIDIAN["border/strong"]
    # Status fills
    profit_bg: str = _OBSIDIAN["status/profit_bg"]
    loss_bg: str = _OBSIDIAN["status/loss_bg"]
    warn_bg: str = _OBSIDIAN["status/warn_bg"]
    info_bg: str = _OBSIDIAN["status/info_bg"]
    # Badges / Stamps
    stamp_ok_color: str = _OBSIDIAN["status/profit"]
    stamp_err_color: str = _OBSIDIAN["status/loss"]
    stamp_warn_color: str = _OBSIDIAN["status/warn"]
    stamp_exec_color: str = _OBSIDIAN["accent/primary"]
    # Analysis Tree steps
    step_running: str = _OBSIDIAN["status/info"]
    step_completed: str = _OBSIDIAN["status/profit"]
    step_failed: str = _OBSIDIAN["status/loss"]
    step_waiting: str = _OBSIDIAN["text/muted"]
    # Context / Bar gauges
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
    """Retrieve ThemePack by name; defaults to retro_vintage (Obsidian); honors NO_COLOR and color_system."""
    if os.environ.get("NO_COLOR") or color_system == "no_color":
        return THEMES["no_color"]
    theme_key = name or os.environ.get("MONIKA_THEME")
    if not theme_key:
        base_pack = THEMES["retro_vintage"]
    else:
        normalized = theme_key.strip().lower().replace("-", "_")
        base_pack = THEMES.get(normalized, THEMES["retro_vintage"])

    active_system = color_system or os.environ.get("MONIKA_COLOR_SYSTEM", "").strip().lower()
    if active_system in ("256", "256color", "16", "16color", "ansi"):
        palette_key = (
            "alabaster"
            if base_pack.name in ("daylight", "alabaster", "light")
            else ("high_contrast" if base_pack.name == "high_contrast" else "obsidian")
        )
        fallback_table = (
            XTERM256_FALLBACKS[palette_key] if active_system in ("256", "256color") else ANSI16_FALLBACKS[palette_key]
        )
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


def build_tui_css(theme: Optional[ThemePack] = None) -> str:
    """Generate theme-aware CSS for Textual TUI dashboard (Monika Swiss Precision)."""
    t = theme or get_theme()
    return f"""
Screen {{
    background: {t.background};
    color: {t.text};
}}

Header {{
    background: {t.surface_raised};
    color: {t.text};
    text-style: bold;
}}

#ticker {{
    height: 3;
    background: {t.surface_raised};
    color: {t.primary};
    padding: 0 1;
    border-bottom: solid {t.border};
}}

#main_tabs {{
    height: 1fr;
}}

TabbedContent {{
    background: {t.background};
    color: {t.text};
}}

Tabs {{
    background: {t.surface};
    color: {t.muted};
    border-bottom: solid {t.border};
}}

Tab {{
    padding: 0 2;
    color: {t.muted};
}}

Tabs > Tab.-active,
Tab.-active {{
    color: {t.background} !important;
    background: {t.accent} !important;
    text-style: bold;
}}

#tab_overview, #tab_analysis, #tab_signals, #tab_risk, #tab_performance, #tab_market, #tab_plugins, #tab_benchmark, #tab_chat {{
    height: 1fr;
    padding: 0;
}}

#main_panels {{
    height: 1fr;
    margin: 0;
    padding: 0;
}}

#main_panels.stacked-panels {{
    layout: vertical;
}}

#main_panels.stacked-panels #positions_container {{
    width: 100%;
    height: 50%;
}}

#main_panels.stacked-panels #activity_container {{
    width: 100%;
    height: 50%;
}}

#positions_container {{
    width: 55%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#activity_container {{
    width: 45%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

.panel_title {{
    background: {t.surface_raised};
    color: {t.primary};
    text-style: bold;
    padding: 0 1;
    height: 2;
    border-bottom: solid {t.border};
}}

#positions_table {{
    height: 1fr;
    background: {t.background};
}}

DataTable {{
    background: {t.background};
    color: {t.text};
}}

DataTable > .datatable--header {{
    background: {t.surface_raised};
    color: {t.muted};
    text-style: bold;
}}

DataTable > .datatable--cursor {{
    background: {t.surface_overlay};
    color: {t.accent};
    text-style: bold;
}}

RichLog {{
    background: {t.background};
    color: {t.text};
}}

Toast {{
    background: {t.surface_overlay};
    color: {t.text};
    border: solid {t.border_strong};
}}

.toast--title {{
    text-style: bold;
    color: {t.primary};
}}

Toast.-information {{
    border-left: outer {t.accent};
}}

Toast.-warning {{
    border-left: outer {t.stamp_warn_color};
}}

Toast.-error {{
    border-left: outer {t.stamp_err_color};
}}

#activity_log {{
    height: 1fr;
    background: {t.background};
    color: {t.text};
}}

#analysis_horizontal, #perf_horizontal, #market_horizontal, #benchmark_horizontal {{
    height: 1fr;
    margin: 0;
    padding: 0;
}}

#signals_container, #risk_container, #plugins_container, #benchmark_left_container, #benchmark_right_container {{
    width: 100%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#benchmark_left_container {{
    width: 55%;
}}

#benchmark_right_container {{
    width: 45%;
}}

#market_macro_container {{
    width: 55%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#market_rates_container {{
    width: 45%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#signals_table, #risk_table, #market_table, #market_rates_table, #plugins_table, #perf_table, #benchmark_leaderboard_table, #benchmark_experiments_table {{
    height: 1fr;
    background: {t.background};
}}

#analysis_container {{
    width: 50%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#cycle_tree {{
    height: 1fr;
    background: {t.background};
    color: {t.text};
    padding: 1;
}}

#analysis_log_container {{
    width: 50%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#analysis_detail_log {{
    height: 1fr;
    background: {t.background};
    color: {t.text};
}}

#perf_left_container {{
    width: 45%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#perf_right_container {{
    width: 55%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#perf_sparkline {{
    padding: 1;
    color: {t.accent};
    background: {t.background};
    height: auto;
}}

#performance_container {{
    height: 1fr;
    padding: 0;
    background: {t.background};
}}

#cmd_input {{
    dock: bottom;
    height: 3;
    background: {t.surface_raised};
    color: {t.text};
    border-top: solid {t.border};
    border: solid {t.border_strong};
}}

#cmd_input:focus {{
    border: heavy {t.accent};
}}

#status_bar {{
    dock: bottom;
    height: 1;
    border: none;
    background: {t.surface};
    color: {t.text};
    padding: 0 1;
}}

Footer {{
    background: {t.surface_raised};
    color: {t.muted};
}}

KillConfirmModalScreen, ApprovalModalScreen, PluginInstallModalScreen {{
    align: center middle;
    background: rgba(0, 0, 0, 0.75);
}}

#kill_dialog, #approval_dialog, #plugin_install_dialog {{
    width: 68;
    height: auto;
    background: {t.surface_overlay};
    border: heavy {t.stamp_err_color};
    padding: 1 2;
}}

#approval_dialog {{
    border: heavy {t.accent};
}}

#plugin_install_dialog {{
    width: 72;
    border: heavy {t.stamp_warn_color};
}}

#kill_title, #approval_title, #plugin_title {{
    text-align: center;
    width: 100%;
    color: {t.stamp_err_color};
    text-style: bold;
    padding-bottom: 1;
    border-bottom: solid {t.border};
}}

#approval_title {{
    color: {t.accent};
}}

#plugin_title {{
    color: {t.stamp_warn_color};
}}

#kill_msg, #approval_desc {{
    text-align: center;
    color: {t.text};
    padding: 1 0;
}}

#kill_buttons, #approval_buttons, #plugin_buttons {{
    align: center middle;
    height: auto;
    margin-top: 1;
}}

#kill_buttons Button, #approval_buttons Button, #plugin_buttons Button {{
    margin: 0 1;
}}
"""


def get_textual_css(theme_name: Optional[str] = None) -> str:
    """Return theme-aware Textual CSS for given theme name or active theme (UX-040, UX-075)."""
    t = get_theme(theme_name)
    return build_tui_css(t)


TUI_CSS: str = build_tui_css()


def build_chat_css(theme: Optional[ThemePack] = None) -> str:
    """Generate theme-aware CSS for Textual chat screen."""
    t = theme or get_theme()
    return f"""
ChatScreen {{
    background: {t.background};
    color: {t.text};
}}

#chat_header {{
    height: 2;
    background: {t.surface_raised};
    color: {t.primary};
    padding: 0 1;
    border-bottom: solid {t.border};
}}

#transcript {{
    height: 1fr;
    background: {t.background};
    color: {t.text};
    padding: 1 2;
}}

#streaming_output {{
    height: auto;
    max-height: 4;
    background: {t.background};
    color: {t.accent};
    padding: 0 2;
}}

#chat_input {{
    dock: bottom;
    background: {t.surface_raised};
    color: {t.text};
    border: solid {t.border_strong};
    height: 3;
}}

#chat_input:focus {{
    border: heavy {t.accent};
}}
"""


def persist_theme_to_settings(theme_name: str, config_path: Optional[str] = None) -> bool:
    """Persist the selected theme name into settings.yaml under ui.theme (Q3)."""
    import re

    import yaml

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

    # 1. Try ruamel.yaml for comment-preserving round-trip
    try:
        from ruamel.yaml import YAML

        ruamel_yaml = YAML()
        ruamel_yaml.preserve_quotes = True
        with open(target_path, "r", encoding="utf-8") as f:
            doc = ruamel_yaml.load(f)
        if doc is None:
            doc = {}
        if "ui" not in doc or not isinstance(doc["ui"], dict):
            doc["ui"] = {}
        doc["ui"]["theme"] = norm_name
        with open(target_path, "w", encoding="utf-8") as f:
            ruamel_yaml.dump(doc, f)
        return True
    except ImportError:
        pass
    except Exception:
        pass

    # 2. Fallback: AtomicConfigWriter update_in_place
    try:
        from monika.core.config.atomic_writer import AtomicConfigWriter

        AtomicConfigWriter.update_in_place(target_path, {"ui": {"theme": norm_name}})
        return True
    except Exception:
        return False
