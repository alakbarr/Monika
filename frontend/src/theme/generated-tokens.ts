// ==============================================================================
// AUTO-GENERATED FILE — DO NOT EDIT MANUALLY
// Source: design/tokens/monika-tokens.json
// Generator: scripts/generate_design_tokens.py
// ==============================================================================

export const OBSIDIAN_TOKENS = {
  "surface/0": "#121316",
  "surface/1": "#17191D",
  "surface/2": "#1E2026",
  "surface/3": "#252830",
  "border/subtle": "#22252D",
  "border/default": "#2E323D",
  "border/strong": "#4B5263",
  "text/primary": "#F3F4F6",
  "text/secondary": "#A1A8B8",
  "text/muted": "#828B9E",
  "accent/primary": "#38BDF8",
  "accent/muted": "#1E3A5F",
  "status/profit": "#10B981",
  "status/profit_bg": "#082F27",
  "status/loss": "#FB7185",
  "status/loss_bg": "#38101C",
  "status/warn": "#F59E0B",
  "status/warn_bg": "#362407",
  "status/info": "#60A5FA",
  "status/info_bg": "#132647"
} as const;

export const ALABASTER_TOKENS = {
  "surface/0": "#FFFFFF",
  "surface/1": "#F7F6F2",
  "surface/2": "#EFECE6",
  "surface/3": "#E5E0D5",
  "border/subtle": "#ECEAE2",
  "border/default": "#D5D2C8",
  "border/strong": "#767268",
  "text/primary": "#111215",
  "text/secondary": "#3F424A",
  "text/muted": "#5C606B",
  "accent/primary": "#0369A1",
  "accent/muted": "#E0F2FE",
  "status/profit": "#0A6A46",
  "status/profit_bg": "#DCFCE7",
  "status/loss": "#C82838",
  "status/loss_bg": "#FEE2E2",
  "status/warn": "#9A5B00",
  "status/warn_bg": "#FEF3C7",
  "status/info": "#1D4ED8",
  "status/info_bg": "#DBEAFE"
} as const;

export const SHARED_GLYPHS = {
  "mode_paper": {
    "unicode": "◈",
    "ascii": "[P]"
  },
  "mode_live": {
    "unicode": "●",
    "ascii": "[L]"
  },
  "status_nominal": {
    "unicode": "●",
    "ascii": "[OK]"
  },
  "status_paused": {
    "unicode": "‖",
    "ascii": "[II]"
  },
  "status_halted": {
    "unicode": "■",
    "ascii": "[!!]"
  },
  "ws_connected": {
    "unicode": "●",
    "ascii": "[*]"
  },
  "ws_stale": {
    "unicode": "◐",
    "ascii": "[~]"
  },
  "ws_offline": {
    "unicode": "○",
    "ascii": "[x]"
  },
  "trend_up": {
    "unicode": "▲",
    "ascii": "^"
  },
  "trend_down": {
    "unicode": "▼",
    "ascii": "v"
  },
  "trend_flat": {
    "unicode": "•",
    "ascii": "-"
  },
  "step_completed": {
    "unicode": "✓",
    "ascii": "[v]"
  },
  "step_running": {
    "unicode": "⟳",
    "ascii": "[~]"
  },
  "step_failed": {
    "unicode": "✗",
    "ascii": "[X]"
  },
  "step_waiting": {
    "unicode": "○",
    "ascii": "[ ]"
  },
  "step_skipped": {
    "unicode": "─",
    "ascii": "[-]"
  },
  "chat_user": {
    "unicode": "›",
    "ascii": ">"
  },
  "chat_agent": {
    "unicode": "◆",
    "ascii": "*"
  },
  "chat_think": {
    "unicode": "◌",
    "ascii": "."
  },
  "chat_tool": {
    "unicode": "⚙",
    "ascii": "#"
  },
  "chat_error": {
    "unicode": "✗",
    "ascii": "!"
  }
} as const;

export const CANONICAL_CHAPTERS = [
  {
    "shortcut": "1",
    "id": "desk",
    "roman": "I",
    "label": "I. Capital",
    "title": "Capital & Execution",
    "tui_tab": "tab-overview"
  },
  {
    "shortcut": "2",
    "id": "journal",
    "roman": "II",
    "label": "II. Journal",
    "title": "Signals & Ledger",
    "tui_tab": "tab-signals"
  },
  {
    "shortcut": "3",
    "id": "risk",
    "roman": "III",
    "label": "III. Risk",
    "title": "Risk & Token Audit",
    "tui_tab": "tab-risk"
  },
  {
    "shortcut": "4",
    "id": "intelligence",
    "roman": "IV",
    "label": "IV. Lab",
    "title": "Intelligence & Backtest",
    "tui_tab": "tab-analysis"
  },
  {
    "shortcut": "5",
    "id": "atelier",
    "roman": "V",
    "label": "V. Atelier",
    "title": "HITL Console & Config",
    "tui_tab": "tab-chat"
  }
] as const;
