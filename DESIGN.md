---
name: monika-design-system
description: Authoritative unified design specification for the Monika Autonomous Quantitative Trading Desk across Web Dashboard (React 19 + Vite), Windows Desktop Native App (Tauri v2), Android Remote Companion (Tauri v2 Mobile), 1-Screen Windows Installer (NSIS), and Terminal UI / TUI (Textual + Rich). Reference whenever editing UI components, layouts, or stylesheets.
---

# DESIGN.md — Monika Unified Design System Specification (v6.0)
### Monika Swiss Precision · 4 Canonical Surfaces + Terminal UI · Dual Mode

> "Where autonomous quantitative rigor meets optical architectural clarity — one unified visual identity across Web, Windows Desktop, Android Remote, 1-Screen Installer, and Terminal, zero decorative noise, zero fail-open fallbacks, and 100% typographic and numerical truth."

---

## 1. Unified Design Philosophy ("Monika Swiss Precision")

Monika is a single product experienced across **4 first-class visual surfaces** alongside the headless/SSH Terminal UI:
- **Surface 1 — Web Dashboard**: React 19 + Vite (`frontend/`) with locally bundled `@fontsource` fonts (`Plus Jakarta Sans`, `JetBrains Mono`, `Instrument Serif` — zero external CDN calls) and DI-tested `nativeBridge.ts` link/blob/clipboard containment.
- **Surface 2 — Windows Desktop Native App**: Tauri v2 WebView2 (`apps/monika-native/`) featuring OS DPAPI Keystore auto-auth, Close-to-Tray lifecycle, `NodeSwitcher` with atomic fail-closed reset (`UNVERIFIED` + `AbortController` + `X-Monika-Target-Node-Id` `409` guard), and the 4-Step Guided Onboarding Hub + Spotlight Tour.
- **Surface 3 — Android Native Remote Companion**: Tauri v2 Android (`apps/monika-native/src-tauri/gen/android/` + `frontend/src/components/mobile/`) implementing a Mobile-First 5-Tab Bottom Shell (`Cockpit` | `Positions` | `Chat AI` | `Risk` | `Control`), `BiometricPrompt` HITL trade approval, `onResume` >5-minute biometric re-lock, high-contrast red `Slide-to-Kill` trigger, Web PTY hidden on mobile, and concise bilingual (`ID` / `EN`, 1-1-1) microcopy.
- **Surface 4 — 1-Screen Native Installer**: NSIS custom page (`apps/monika-native/src-tauri/nsis/hooks.nsh`) unifying package (`Trial` / `Full`) and deployment mode (`PC Lokal` / `VPS 24/7` / `Remote Saja`) onto one clean screen while keeping user trading data in `%LOCALAPPDATA%\Monika` intact on uninstall by default.
- **Terminal UI (TUI) & CLI**: Textual + Rich (`src/monika/interfaces/cli/`) sharing identical semantic colors, glyphs, and formatting contracts.

Operators switching between browser and terminal experience **one unified design family**:
1. **Single Source of Truth (`design/tokens/monika-tokens.json`)**:
   - All semantic colors (`obsidian`, `alabaster`, `high_contrast`), spacing scales, radius scales, motion timings, status glyphs, and the 5 canonical chapters are defined in W3C Design Tokens format at `design/tokens/monika-tokens.json`.
   - `venv\Scripts\python.exe scripts/generate_design_tokens.py` deterministically generates:
     - `frontend/src/theme/generated-tokens.css`
     - `frontend/src/theme/generated-tokens.ts`
     - `src/monika/interfaces/cli/generated_tokens.py` (including CIELAB $\Delta E_{76}$ nearest-neighbor `XTERM256_FALLBACKS` and `ANSI16_FALLBACKS`).
   - Drift check: `venv\Scripts\python.exe scripts/generate_design_tokens.py --check`.
2. **Solid Layered Architectural Surfaces (No Decorative Refraction)**:
   - Depth is communicated via 4 crisp surface steps (`surface/0` through `surface/3`) and `1px solid` structural hairlines (`border/subtle`, `border/default`, `border/strong`).
   - Web avoids heavy `backdrop-filter: blur(24px)` or SVG refraction filters; TUI avoids legacy `double` box-drawing borders in favor of clean `solid` (`─ │ ┌ ┐ └ ┘`) and `heavy` (`━ ┃`) borders.
3. **Strict Non-Color Redundancy (WCAG 2.2 AA — 1.4.1 & 1.4.3)**:
   - Every semantic state pairs hex color with an explicit symbol or glyph (`+`/`-`, `▲`/`▼`, `✓`/`✗`, `●`/`◐`/`○`, `■`, `◆`, `›`) so meaning is preserved even under `NO_COLOR=1` or monochrome terminals.
4. **Sculptural Hero Equity Monument (Strict Fail-Closed Telemetry)**:
   - Portfolio net liquidation value is rendered with `tabular-nums`. If verified account equity is unavailable, the display fails closed (`UNVERIFIED`) and never fabricates fallback numbers.

---

## 2. Canonical Color Tokens (WCAG 2.2 AA Verified)

### 2.1 Dark Mode — Graphite Obsidian (`obsidian` — Default on TUI & Dark Web)

| Semantic Token | Hex | Contrast vs `surface/0` (`#121316`) | Role |
|---|---|---|---|
| `surface/0` | `#121316` | — | Base architectural canvas (Web & TUI `Screen`) |
| `surface/1` | `#17191D` | — | Standard panel, card, and even table row surface |
| `surface/2` | `#1E2026` | — | Raised surface, table header, input control, L0 ribbon |
| `surface/3` | `#252830` | — | Modal, command palette, active tab surface |
| `border/subtle` | `#22252D` | — | Internal row divider hairline |
| `border/default` | `#2E323D` | — | Standard 1px structural panel border |
| `border/strong` | `#4B5263` | `3.1:1` | Focused or emphasized structural border |
| `text/primary` | `#F3F4F6` | `16.4:1` | Primary crisp ink |
| `text/secondary` | `#A1A8B8` | `7.6:1` | Secondary labels & column headers |
| `text/muted` | `#828B9E` | `5.5:1` (`5.14:1` vs `surface/1`) | Captions, kickers, & timestamps |
| `accent/primary` | `#38BDF8` | `8.9:1` | Interactive focus ring & active indicator |
| `status/profit` | `#10B981` | `7.4:1` | Positive PnL (`+`), BUY (`▲`), NOMINAL (`●`), PASS (`✓`) |
| `status/loss` | `#F43F5E` | `5.1:1` | Negative PnL (`-`), SELL (`▼`), HALTED (`■`), FAIL (`✗`) |
| `status/warn` | `#F59E0B` | `8.6:1` | PAPER mode (`◆`), STALE (`◐`), warning threshold |
| `status/info` | `#60A5FA` | `6.7:1` | Running pipeline stage (`▶`), telemetry info |

### 2.2 Light Mode — Pure Alabaster (`alabaster` — Light Web & TUI `daylight`/`alabaster`)

| Semantic Token | Hex | Contrast vs `surface/0` (`#FFFFFF`) | Role |
|---|---|---|---|
| `surface/0` | `#FFFFFF` | — | Pure Alabaster base canvas |
| `surface/1` | `#F7F6F2` | — | Warm stone panel and card surface |
| `surface/2` | `#EFECE6` | — | Raised surface, table header, input control |
| `surface/3` | `#E5E0D5` | — | Modal, command palette, active tab surface |
| `border/subtle` | `#E8E4DB` | — | Internal row divider hairline |
| `border/default` | `#D5CFC2` | — | Standard 1px structural panel border |
| `border/strong` | `#7A7365` | `4.6:1` | Focused or emphasized structural border |
| `text/primary` | `#111315` | `18.6:1` | Primary carbon ink |
| `text/secondary` | `#4B5262` | `7.9:1` | Secondary labels & column headers |
| `text/muted` | `#5C6475` | `5.9:1` (`5.46:1` vs `surface/1`) | Captions, kickers, & timestamps |
| `accent/primary` | `#0369A1` | `6.1:1` | Interactive focus ring & active indicator |
| `status/profit` | `#047857` | `5.5:1` | Positive PnL (`+`), BUY (`▲`), NOMINAL (`●`), PASS (`✓`) |
| `status/loss` | `#BE123C` | `6.5:1` | Negative PnL (`-`), SELL (`▼`), HALTED (`■`), FAIL (`✗`) |
| `status/warn` | `#B45309` | `5.0:1` | PAPER mode (`◆`), STALE (`◐`), warning threshold |
| `status/info` | `#1D4ED8` | `6.7:1` | Running pipeline stage (`▶`), telemetry info |

---

## 3. Cross-Medium Translation Matrix (Web, Desktop/Android Native & TUI)

| Design Dimension | Web & Desktop Native (CSS / Pixels) | Android Remote Shell (`mobile/`) | Terminal UI (Textual / Cells) |
|---|---|---|---|
| **Spacing Scale** | `4px` (`xs`), `8px` (`sm`), `12px` (`md`), `16px` (`lg`), `24px` (`xl`), `32px` (`2xl`) | Min `44px` touch targets, `56px` 5-Tab bottom nav + safe-area insets | `0 1` (`xs`/`sm`), `1 1` (`md`), `1 2` (`lg`/`xl`), `2 3` (`2xl`) |
| **Elevation & Borders** | `surface/0..3` + `1px solid var(--token-border-default)` + `border-radius: 4px..6px` | `surface/0..2` cards, high-contrast `status/loss` `Slide-to-Kill` rail, zero hover-only controls | `surface/0..3` + `border: solid <border/default>` (focused/modal: `border: heavy <accent/primary>`) |
| **Typography** | `--font-sans` (`Plus Jakarta Sans`), `--font-mono` (`JetBrains Mono`, `tabular-nums`), `--font-editorial` (`Instrument Serif`) — 100% bundled offline | Same bundled local fonts, `tabular-nums` on compact balance/PnL monuments, Web PTY suppressed | Terminal monospace with hierarchy via `bold`, `dim`, UPPERCASE tracking, and right-aligned tabular numeric columns |
| **Motion & Node State** | `150ms cubic-bezier(0.16, 1, 0.3, 1)` (`0ms` under `prefers-reduced-motion: reduce`); node switch resets metrics to `UNVERIFIED` until verified | Biometric re-lock on `onResume` >5 min; explicit `UNVERIFIED` state during node/transport failover | Flicker-free in-place cell updates (`update_cell`) and semantic highlight stamps |

---

## 4. Shared Navigation & 5 Canonical Chapters

Both Web and TUI share the 5 canonical chapters bound to keys `1`–`5`:

| Key | Chapter | Web Default Sub-Tab | TUI Tab ID | Scope |
|---|---|---|---|---|
| `1` | **I. Capital** | `overview` | `tab_overview` | Equity, Open Positions, Market Quotes & Macro Rates |
| `2` | **II. Journal** | `intelligence` | `tab_analysis` | LangGraph 5-Stage Pipeline DAG, Signals & Dialectics |
| `3` | **III. Risk** | `risk` | `tab_risk` | Mechanical Fortress 8-Check Scorecard, Drawdown & Graduation Gate |
| `4` | **IV. Lab** | `backtest` | `tab_performance` | Performance Metrics, Backtest Engine & Token Cost Audit |
| `5` | **V. Atelier** | `config` | `tab_plugins` | System Configuration, Plugins, Observability & Console (`c` for `tab_chat`) |

---

## 5. Cross-Language Data Formatting Contract

Implemented in `frontend/src/lib/formatters.ts` and `src/monika/interfaces/cli/formatters.py`, verified against `tests/fixtures/format_cases.json`:
- **Currency (`usd`)**: Sign always precedes `$`: `+$1,250.50`, `-$25.50`, `$0.00` (never `$-25.50`).
- **Percentage (`pct`)**: `+2.45%`, `-0.80%`, `0.00%`.
- **Instrument Price (`price`)**:
  - `JPY` pairs, metals (`XAU`, `XAG`), crypto (`BTC`, `ETH`), oil (`XTI`, `XBR`), indices, or prices $\ge 100$: **2 decimals** (`2645.30`, `154.32`).
  - Standard FX pairs (`EURUSD`, `GBPUSD`, `AUDUSD`, etc.): **5 decimals** (`1.08452`).
- **Lots (`lots`)**: Always **2 decimals** (`0.10`).
- **Rich Markup Safety (TUI)**: Literal bracketed badges (`\[NOMINAL]`, `\[HALTED]`, `\[PAPER·AUTO]`) must always escape `[` as `\[` via `rich_escape_brackets()`.

---

## 6. Anti-Regression Checklist (Mandatory Before Every UI Commit)

1. Run `venv\Scripts\python.exe scripts/generate_design_tokens.py --check` (must report `0 drift`).
2. Never hardcode legacy hex colors (`#14120E`, `#F5BD38`, `#D97724`) or `border: double` in TUI or Web components.
3. Never write unescaped `[TAG]` in Rich/Textual strings where `TAG` is not a valid Rich style.
4. Preserve explicit confirmation modals on all dangerous actions (`kill`, `close ticket`, `pause`, HITL order approve/veto).
5. Verify WCAG 2.2 AA contrast ($\ge 4.5:1$) and multi-resolution layout (`tests/interfaces/test_design_token_drift.py`).
