# ==============================================================================
# File: src/monika/interfaces/cli/chat/theme.py
# Description: Design System Tokens, Glyphs, and Palette for Monika CLI Chat
# ==============================================================================

"""Design tokens, typographic glyphs, and box-drawing elements for Monika Chat CLI.

Harmonized with the Monika Swiss Precision design system (`generated_tokens.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

from monika.interfaces.cli.generated_tokens import SHARED_GLYPHS
from monika.interfaces.cli.theme import (
    BEAR_LOSS,
    BORDER,
    BRASS,
    BULL_PROFIT,
    CHARCOAL,
    DIM,
    MUTED,
    PAPER,
    PHOSPHOR_AMBER,
    SURFACE,
    WARN_AMBER,
    ThemePack,
    get_theme,
)

# Semantic UI Glyphs (non-color role differentiators for WCAG 1.4.1)
GLYPH_USER = SHARED_GLYPHS["chat_user"]["unicode"]
GLYPH_AGENT = SHARED_GLYPHS["chat_agent"]["unicode"]
GLYPH_THINK = SHARED_GLYPHS["chat_think"]["unicode"]
GLYPH_TOOL = SHARED_GLYPHS["chat_tool"]["unicode"]
GLYPH_SUCCESS = SHARED_GLYPHS["step_completed"]["unicode"]
GLYPH_ERROR = SHARED_GLYPHS["chat_error"]["unicode"]
GLYPH_WARN = "!"
GLYPH_ARROW_RIGHT = "→"
GLYPH_DOT = "•"
GLYPH_BRANCH = "├──"
GLYPH_CORNER = "└──"
GLYPH_VERTICAL = "│"

# Box Elements
BOX_ROUND_TOP_LEFT = "╭"
BOX_ROUND_TOP_RIGHT = "╮"
BOX_ROUND_BOTTOM_LEFT = "╰"
BOX_ROUND_BOTTOM_RIGHT = "╯"
BOX_HORIZONTAL = "─"
BOX_VERTICAL = "│"
BOX_DOUBLE_HORIZONTAL = "═"
BOX_DOUBLE_VERTICAL = "║"
BOX_DOUBLE_TOP_LEFT = "╔"
BOX_DOUBLE_TOP_RIGHT = "╗"
BOX_DOUBLE_BOTTOM_LEFT = "╚"
BOX_DOUBLE_BOTTOM_RIGHT = "╝"


@dataclass
class ChatPalette:
    """Color tokens tailored for interactive CLI chat."""

    primary: str = PHOSPHOR_AMBER
    accent: str = BRASS
    user: str = BRASS
    agent: str = PHOSPHOR_AMBER
    thinking: str = MUTED
    thinking_border: str = DIM
    tool: str = BRASS
    tool_dim: str = MUTED
    success: str = BULL_PROFIT
    danger: str = BEAR_LOSS
    warning: str = WARN_AMBER
    text: str = PAPER
    muted: str = MUTED
    dim: str = DIM
    border: str = BORDER
    surface: str = SURFACE
    background: str = CHARCOAL


def get_chat_palette(theme_name: str = "swiss_precision") -> ChatPalette:
    """Derive chat color tokens from active system ThemePack."""
    tp: ThemePack = get_theme(theme_name)
    return ChatPalette(
        primary=tp.primary,
        accent=tp.accent,
        user=tp.accent,
        agent=tp.primary,
        thinking=tp.muted,
        thinking_border=tp.dim,
        tool=tp.accent,
        tool_dim=tp.muted,
        success=tp.profit,
        danger=tp.loss,
        warning=tp.warn,
        text=tp.text,
        muted=tp.muted,
        dim=tp.dim,
        border=tp.border,
        surface=tp.surface,
        background=tp.background,
    )
