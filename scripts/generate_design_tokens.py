#!/usr/bin/env python3
"""Generate Web (CSS/TS) and TUI (Python/Rich/Textual) design tokens from design/tokens/monika-tokens.json.

Single Source of Truth generator for the Monika Swiss Precision Design System.
Automatically computes CIELAB (Delta E 76) perceptual nearest-neighbor fallbacks
for xterm-256 and ANSI-16 terminal modes.

Usage:
    venv\\Scripts\\python.exe scripts/generate_design_tokens.py
    venv\\Scripts\\python.exe scripts/generate_design_tokens.py --check
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
TOKENS_SOURCE_PATH = REPO_ROOT / "design" / "tokens" / "monika-tokens.json"
WEB_CSS_OUT = REPO_ROOT / "frontend" / "src" / "theme" / "generated-tokens.css"
WEB_TS_OUT = REPO_ROOT / "frontend" / "src" / "theme" / "generated-tokens.ts"
TUI_PY_OUT = REPO_ROOT / "src" / "monika" / "interfaces" / "cli" / "generated_tokens.py"

# Standard ANSI-16 reference RGB coordinates for perceptual nearest-neighbor matching
ANSI_16_PALETTE: list[tuple[str, tuple[int, int, int]]] = [
    ("black", (12, 13, 16)),
    ("red", (190, 38, 51)),
    ("green", (16, 145, 95)),
    ("yellow", (195, 130, 15)),
    ("blue", (35, 95, 200)),
    ("magenta", (165, 60, 175)),
    ("cyan", (20, 145, 185)),
    ("white", (175, 180, 190)),
    ("bright_black", (95, 102, 115)),
    ("bright_red", (244, 63, 94)),
    ("bright_green", (16, 185, 129)),
    ("bright_yellow", (245, 158, 11)),
    ("bright_blue", (96, 165, 250)),
    ("bright_magenta", (217, 119, 242)),
    ("bright_cyan", (56, 189, 248)),
    ("bright_white", (243, 244, 246)),
]


def hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    """Convert #RRGGBB hex string to (R, G, B) tuple in 0..255."""
    clean = hex_str.lstrip("#")
    if len(clean) == 3:
        clean = "".join(c * 2 for c in clean)
    return (int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16))


def rgb_to_lab(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    """Convert sRGB (0..255) to CIELAB (L*, a*, b*) under D65 illuminant."""
    r, g, b = (c / 255.0 for c in rgb)
    r = ((r + 0.055) / 1.055) ** 2.4 if r > 0.04045 else r / 12.92
    g = ((g + 0.055) / 1.055) ** 2.4 if g > 0.04045 else g / 12.92
    b = ((b + 0.055) / 1.055) ** 2.4 if b > 0.04045 else b / 12.92

    x = (r * 0.4124564 + g * 0.3575761 + b * 0.1804375) / 0.95047
    y = (r * 0.2126729 + g * 0.7151522 + b * 0.0721750) / 1.00000
    z = (r * 0.0193339 + g * 0.1191920 + b * 0.9503041) / 1.08883

    def f(t: float) -> float:
        delta = 6.0 / 29.0
        if t > delta**3:
            return t ** (1.0 / 3.0)
        return t / (3.0 * delta**2) + 4.0 / 29.0

    fx, fy, fz = f(x), f(y), f(z)
    l_star = 116.0 * fy - 16.0
    a_star = 500.0 * (fx - fy)
    b_star = 200.0 * (fy - fz)
    return (l_star, a_star, b_star)


def delta_e_76(lab1: tuple[float, float, float], lab2: tuple[float, float, float]) -> float:
    """Compute Euclidean distance in CIELAB space."""
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(lab1, lab2, strict=True)))


def build_xterm_256_palette() -> list[tuple[int, tuple[int, int, int]]]:
    """Build standard xterm-256 palette indices 16..255 (6x6x6 cube + 24 grayscale steps)."""
    levels = [0, 95, 135, 175, 215, 255]
    palette: list[tuple[int, tuple[int, int, int]]] = []
    for idx in range(16, 232):
        n = idx - 16
        r = levels[(n // 36) % 6]
        g = levels[(n // 6) % 6]
        b = levels[n % 6]
        palette.append((idx, (r, g, b)))
    for idx in range(232, 256):
        gray = 8 + (idx - 232) * 10
        palette.append((idx, (gray, gray, gray)))
    return palette


XTERM_256_PALETTE = build_xterm_256_palette()


def nearest_xterm256(hex_str: str) -> str:
    """Return Rich/Textual 256-color string 'color(N)' closest in CIELAB space."""
    target_lab = rgb_to_lab(hex_to_rgb(hex_str))
    best_idx = 232
    best_dist = float("inf")
    for idx, rgb in XTERM_256_PALETTE:
        dist = delta_e_76(target_lab, rgb_to_lab(rgb))
        if dist < best_dist:
            best_dist = dist
            best_idx = idx
    return f"color({best_idx})"


def nearest_ansi16(hex_str: str) -> str:
    """Return Rich/Textual ANSI-16 color name closest in CIELAB space."""
    target_lab = rgb_to_lab(hex_to_rgb(hex_str))
    best_name = "white"
    best_dist = float("inf")
    for name, rgb in ANSI_16_PALETTE:
        dist = delta_e_76(target_lab, rgb_to_lab(rgb))
        if dist < best_dist:
            best_dist = dist
            best_name = name
    return best_name


def flatten_color_theme(theme_node: dict[str, Any]) -> dict[str, str]:
    """Flatten nested W3C color tokens into semantic slash keys (e.g. 'surface/0': '#121316')."""
    flat: dict[str, str] = {}
    for group_key, group_val in theme_node.items():
        if isinstance(group_val, dict):
            for item_key, item_val in group_val.items():
                if isinstance(item_val, dict) and "$value" in item_val:
                    flat[f"{group_key}/{item_key}"] = str(item_val["$value"])
    return flat


def render_web_css(data: dict[str, Any]) -> str:
    """Render frontend/src/theme/generated-tokens.css."""
    obs = flatten_color_theme(data["color"]["obsidian"])
    ala = flatten_color_theme(data["color"]["alabaster"])
    spacing = {k: v["$value"] for k, v in data["spacing"].items()}
    radius = {k: v["$value"] for k, v in data["radius"].items()}
    motion = {k: v["$value"] for k, v in data["motion"].items()}

    lines = [
        "/* ==========================================================================",
        " * AUTO-GENERATED FILE — DO NOT EDIT MANUALLY",
        " * Source: design/tokens/monika-tokens.json",
        " * Generator: scripts/generate_design_tokens.py",
        " * ========================================================================== */",
        "",
        ":root,",
        '[data-theme="dark"] {',
        "  /* Semantic Surface Hierarchy (Obsidian Dark) */",
        f"  --token-surface-0: {obs['surface/0']};",
        f"  --token-surface-1: {obs['surface/1']};",
        f"  --token-surface-2: {obs['surface/2']};",
        f"  --token-surface-3: {obs['surface/3']};",
        "",
        "  /* Semantic Borders */",
        f"  --token-border-subtle: {obs['border/subtle']};",
        f"  --token-border-default: {obs['border/default']};",
        f"  --token-border-strong: {obs['border/strong']};",
        "",
        "  /* Semantic Typography Ink */",
        f"  --token-text-primary: {obs['text/primary']};",
        f"  --token-text-secondary: {obs['text/secondary']};",
        f"  --token-text-muted: {obs['text/muted']};",
        "",
        "  /* Semantic Accent & Financial Status */",
        f"  --token-accent-primary: {obs['accent/primary']};",
        f"  --token-accent-muted: {obs['accent/muted']};",
        f"  --token-status-profit: {obs['status/profit']};",
        f"  --token-status-profit-bg: {obs['status/profit_bg']};",
        f"  --token-status-loss: {obs['status/loss']};",
        f"  --token-status-loss-bg: {obs['status/loss_bg']};",
        f"  --token-status-warn: {obs['status/warn']};",
        f"  --token-status-warn-bg: {obs['status/warn_bg']};",
        f"  --token-status-info: {obs['status/info']};",
        f"  --token-status-info-bg: {obs['status/info_bg']};",
        "",
        "  /* Spacing Scale (4/8px Grid) */",
        f"  --token-space-1: {spacing['1']};",
        f"  --token-space-2: {spacing['2']};",
        f"  --token-space-3: {spacing['3']};",
        f"  --token-space-4: {spacing['4']};",
        f"  --token-space-5: {spacing['5']};",
        f"  --token-space-6: {spacing['6']};",
        "",
        "  /* Radius Scale */",
        f"  --token-radius-none: {radius['none']};",
        f"  --token-radius-xs: {radius['xs']};",
        f"  --token-radius-sm: {radius['sm']};",
        f"  --token-radius-md: {radius['md']};",
        f"  --token-radius-lg: {radius['lg']};",
        "",
        "  /* Motion Scale */",
        f"  --token-motion-fast: {motion['fast']};",
        f"  --token-motion-normal: {motion['normal']};",
        f"  --token-motion-slow: {motion['slow']};",
        f"  --token-motion-easing: {motion['easing']};",
        "}",
        "",
        '[data-theme="light"] {',
        "  /* Semantic Surface Hierarchy (Pure Alabaster Light) */",
        f"  --token-surface-0: {ala['surface/0']};",
        f"  --token-surface-1: {ala['surface/1']};",
        f"  --token-surface-2: {ala['surface/2']};",
        f"  --token-surface-3: {ala['surface/3']};",
        "",
        "  /* Semantic Borders */",
        f"  --token-border-subtle: {ala['border/subtle']};",
        f"  --token-border-default: {ala['border/default']};",
        f"  --token-border-strong: {ala['border/strong']};",
        "",
        "  /* Semantic Typography Ink */",
        f"  --token-text-primary: {ala['text/primary']};",
        f"  --token-text-secondary: {ala['text/secondary']};",
        f"  --token-text-muted: {ala['text/muted']};",
        "",
        "  /* Semantic Accent & Financial Status */",
        f"  --token-accent-primary: {ala['accent/primary']};",
        f"  --token-accent-muted: {ala['accent/muted']};",
        f"  --token-status-profit: {ala['status/profit']};",
        f"  --token-status-profit-bg: {ala['status/profit_bg']};",
        f"  --token-status-loss: {ala['status/loss']};",
        f"  --token-status-loss-bg: {ala['status/loss_bg']};",
        f"  --token-status-warn: {ala['status/warn']};",
        f"  --token-status-warn-bg: {ala['status/warn_bg']};",
        f"  --token-status-info: {ala['status/info']};",
        f"  --token-status-info-bg: {ala['status/info_bg']};",
        "}",
        "",
    ]
    return "\n".join(lines)


def render_web_ts(data: dict[str, Any]) -> str:
    """Render frontend/src/theme/generated-tokens.ts."""
    obs = flatten_color_theme(data["color"]["obsidian"])
    ala = flatten_color_theme(data["color"]["alabaster"])
    glyphs = data["glyphs"]
    chapters = data["chapters"]

    lines = [
        "// ==============================================================================",
        "// AUTO-GENERATED FILE — DO NOT EDIT MANUALLY",
        "// Source: design/tokens/monika-tokens.json",
        "// Generator: scripts/generate_design_tokens.py",
        "// ==============================================================================",
        "",
        "export const OBSIDIAN_TOKENS = " + json.dumps(obs, indent=2) + " as const;",
        "",
        "export const ALABASTER_TOKENS = " + json.dumps(ala, indent=2) + " as const;",
        "",
        "export const SHARED_GLYPHS = " + json.dumps(glyphs, indent=2, ensure_ascii=False) + " as const;",
        "",
        "export const CANONICAL_CHAPTERS = " + json.dumps(chapters, indent=2, ensure_ascii=False) + " as const;",
        "",
    ]
    return "\n".join(lines)


def _fmt_nested_str_dict(d: dict[str, dict[str, str]]) -> str:
    out = ["{"]
    for outer_k, inner in d.items():
        out.append(f'    "{outer_k}": {{')
        for k, v in inner.items():
            out.append(f'        "{k}": {json.dumps(v, ensure_ascii=False)},')
        out.append("    },")
    out.append("}")
    return "\n".join(out)


def render_tui_py(data: dict[str, Any]) -> str:
    """Render src/monika/interfaces/cli/generated_tokens.py."""
    themes_flat: dict[str, dict[str, str]] = {}
    fallbacks_256: dict[str, dict[str, str]] = {}
    fallbacks_16: dict[str, dict[str, str]] = {}

    for theme_name in ("obsidian", "alabaster", "high_contrast"):
        flat = flatten_color_theme(data["color"][theme_name])
        themes_flat[theme_name] = flat
        fallbacks_256[theme_name] = {k: nearest_xterm256(v) for k, v in flat.items()}
        fallbacks_16[theme_name] = {k: nearest_ansi16(v) for k, v in flat.items()}

    spacing_tui = {k: v["tui_cells"] for k, v in data["spacing"].items()}
    spacing_str = "{" + ", ".join(f'"{k}": "{v}"' for k, v in spacing_tui.items()) + "}"

    glyph_lines = ["{"]
    for gk, gv in data["glyphs"].items():
        u_str = json.dumps(gv["unicode"], ensure_ascii=False)
        a_str = json.dumps(gv["ascii"], ensure_ascii=False)
        glyph_lines.append(f'    "{gk}": {{"unicode": {u_str}, "ascii": {a_str}}},')
    glyph_lines.append("}")

    chap_lines = ["["]
    for ch in data["chapters"]:
        chap_lines.append("    {")
        for ck, cv in ch.items():
            chap_lines.append(f'        "{ck}": {json.dumps(cv, ensure_ascii=False)},')
        chap_lines.append("    },")
    chap_lines.append("]")

    lines = [
        "# ==============================================================================",
        "# AUTO-GENERATED FILE — DO NOT EDIT MANUALLY",
        "# Source: design/tokens/monika-tokens.json",
        "# Generator: scripts/generate_design_tokens.py",
        "# ==============================================================================",
        "",
        '"""Auto-generated Monika Swiss Precision design tokens for Textual TUI & Rich CLI."""',
        "",
        "from __future__ import annotations",
        "",
        f"TOKEN_PALETTES: dict[str, dict[str, str]] = {_fmt_nested_str_dict(themes_flat)}",
        "",
        f"XTERM256_FALLBACKS: dict[str, dict[str, str]] = {_fmt_nested_str_dict(fallbacks_256)}",
        "",
        f"ANSI16_FALLBACKS: dict[str, dict[str, str]] = {_fmt_nested_str_dict(fallbacks_16)}",
        "",
        f"TUI_SPACING_CELLS: dict[str, str] = {spacing_str}",
        "",
        f"SHARED_GLYPHS: dict[str, dict[str, str]] = {'\n'.join(glyph_lines)}",
        "",
        f"CANONICAL_CHAPTERS: list[dict[str, str]] = {'\n'.join(chap_lines)}",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Monika unified design tokens.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify generated files are up to date without modifying them.",
    )
    args = parser.parse_args()

    if not TOKENS_SOURCE_PATH.exists():
        sys.stderr.write(f"ERROR: Token source file missing: {TOKENS_SOURCE_PATH}\n")
        return 1

    data = json.loads(TOKENS_SOURCE_PATH.read_text(encoding="utf-8"))

    outputs: list[tuple[Path, str]] = [
        (WEB_CSS_OUT, render_web_css(data)),
        (WEB_TS_OUT, render_web_ts(data)),
        (TUI_PY_OUT, render_tui_py(data)),
    ]

    if args.check:
        drifted: list[Path] = []
        for path, expected in outputs:
            if not path.exists():
                drifted.append(path)
                continue
            actual = path.read_text(encoding="utf-8")
            if actual != expected:
                drifted.append(path)
        if drifted:
            for p in drifted:
                sys.stderr.write(f"DRIFT DETECTED: {p.relative_to(REPO_ROOT)}\n")
            sys.stderr.write("Run `venv\\Scripts\\python.exe scripts/generate_design_tokens.py` to sync.\n")
            return 1
        sys.stdout.write("Design tokens are in sync (0 drift).\n")
        return 0

    for path, content in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        sys.stdout.write(f"Generated {path.relative_to(REPO_ROOT)}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
