# Monika UI/UX Overhaul v6.0 — Institutional Swiss Precision across Web, TUI & CLI

> **Document ID**: `DESIGN-UX-V6`
> **Author**: Antigravity Lead Product Designer + Design Engineer
> **Date**: 2026-11-11
> **Status**: `Implemented` (UI/UX Overhaul v6.0 Implemented & Verified Across Web, TUI & CLI — D-09, D-10, D-11 Locked)
> **Target Subsystems**: `frontend/src/`, `src/monika/interfaces/cli/`, `src/monika/interfaces/cli/tui_app/`, `src/monika/interfaces/dashboard/`, `design/tokens/monika-tokens.json`
> **Audit Corpus Reference**: [`docs/ux-audit/FINDINGS.md`](../ux-audit/FINDINGS.md) (`UX-026` – `UX-090`) · [`DESIGN.md`](../../DESIGN.md) v5.0

---

## 1. Executive Summary & Architectural Grounding

Monika is an autonomous multi-agent algorithmic trading system operating under the **Mechanical Fortress** paradigm ([`PRD.md`](../../PRD.md)): AI agents propose structured hypotheses, and the deterministic [`RiskGate`](../../src/monika/domain/risk/risk_gate.py) disposes. Because the repository owner operates Monika across three surfaces—**Web Dashboard** (`React 19 + Vite`), **Terminal UI / TUI** (`Textual`), and **Command-Line Interface / CLI** (`argparse + Rich`)—every pixel, character cell, status badge, and numeric readout must uphold three non-negotiable engineering pillars:

1. **Financial & Operational Truth (Fail-Closed UX)**:
   - Missing, disconnected, or unverified telemetry must display `UNVERIFIED` or `—`—never fake `0.0%` drawdown, `$10,000.00` hardcoded margin, or green `NOMINAL` / `ACTIVE ENGINE` badges when the backend or broker bridge is offline.
   - Paper vs. Live mode (`◆ PAPER` vs `■ LIVE`) must reflect actual runtime configuration and active positions without contradiction between the global header and cockpit ledger.
   - The red `#emergency-halt-btn` (`EMERGENCY HALT`) must stay **permanently mounted and reachable** on all viewports (`1024px`–`1920px` Web, `80×24`–`160×45` TUI). When paused or halted, `RESUME TRADING` renders as an adjacent, distinct button (never replacing `EMERGENCY HALT`), and both require explicit confirmation modals (including the count of open positions to be liquidated on Emergency Halt).
2. **Unified Aesthetic Direction — Monika Swiss Precision v5.0**:
   - [`DESIGN.md`](../../DESIGN.md) v5.0 defines **Monika Swiss Precision** (Graphite Obsidian `#121316` dark canvas, Pure Alabaster `#FFFFFF` light canvas, 1px hairline grid architecture, `Instrument Serif` editorial headings, `Plus Jakarta Sans` UI copy, `JetBrains Mono` `tabular-nums` data).
   - Iteration 3 left behind hybrid 1990s retro/Windows-95 artifacts (`.retro-modal-scrim`, `tr.retro-row-selected`, `--color-win-blue` aliasing bugs that render the `DOSSIER` button 100% invisible at 1.0:1 contrast).
   - This specification completes the unification onto **Monika Swiss Precision v5.0** across all 3 surfaces while preserving all locked functional decisions (`D-01` through `D-08` in [`docs/ux-audit/DECISIONS.md`](../ux-audit/DECISIONS.md)) and existing test contracts (`tests/test_cli.py`, `tests/fixtures/format_cases.json`).
3. **Empirical Performance & Ergonomic Rigor**:
   - **Web Cold LCP**: `3,624 ms` → `< 1,500 ms` (by decoupling L0 critical telemetry `overview`/`positions`/`riskState` from slow secondary analytics in `dashboardStore.ts:fetchAll()`, lazy-loading `CandlestickChart` in `App.tsx`, and eliminating the false-alarm red disconnect banner CLS on initial mount).
   - **TUI Tab Switch & Refresh**: `463.9 ms` tab switch → `< 50 ms` (by removing synchronous toast spam and offloading plugin disk I/O) and `58.3 ms` refresh → `< 16 ms` (by skipping redundant `DataTable.clear()` rebuilds when row keys/snapshots are unchanged or updating fixed tables in-place).
   - **CLI Startup (`monika --help`)**: `13,572 ms` → `< 400 ms` (by deferring eager imports of `monika.application.main`, SQLAlchemy, Alembic, and LangGraph via PEP 562 `__getattr__` in `main.py` so `unittest.mock.patch` in `tests/test_cli.py` remains 100% compatible).

---

## 2. Empirical Baseline Metrics & Quality Targets

All measurements below were captured empirically in Phase 1 before touching any code (full raw logs in `scratch/ux/perf/before.md`, `scratch/ux/perf/tui_before.md`, and `scratch/ux/perf/cli_before.md`):

| Surface & Metric | Empirical Baseline (`Before`) | Target Budget (§7) | Root Cause & Architectural Fix |
| :--- | :--- | :--- | :--- |
| **Web Cold Load LCP** (`1440×900`) | **3,624 ms** (FCP `2,468 ms`) | **< 1,500 ms** | `dashboardStore.ts:221-280` blocks `loading: false` until all 14 endpoints settle, and `App.tsx:27` eagerly bundles `CandlestickChart`. **Fix**: Two-stage L0 fetch in `dashboardStore.ts` + lazy-load `CandlestickChart`. |
| **Web Initial CLS & Banner Flash** | Red `STALE TELEMETRY` banner flashes for 300–500ms on load (`video_01`–`04`) | **0 false-alarm flashes**, CLS **< 0.05** | `CockpitBar.tsx` checks `!wsConnected` on frame 0 before WebSocket handshake or L0 REST fetch settles. **Fix**: Bounded 2.0s initial load grace period before showing disconnect banner. |
| **Web Chapter Switch Latency** | `1` Capital: **366.1 ms**; `2`–`5`: `41–96 ms` | **< 100 ms** all chapters | Eager re-mounting of `CandlestickChart` + `CockpitBar` subtrees. **Fix**: Lazy chart boundary + memoized table rows. |
| **Web Heap Delta (20 Tab Switches)** | **+0.12 MB** (`11.65 MB` → `11.77 MB`) | **< +10 MB** | Passing (preserve clean WebSocket/interval teardown). |
| **TUI Cold Start to First Frame** | **314.8 ms** | **< 800 ms** | Passing (preserve). |
| **TUI Chapter Switch (`1`–`5`)** | **463.9 ms** avg (`499.9 ms` max) | **< 50 ms** | `navigation.py:164` mounts a `self.notify()` toast DOM widget on every keypress; `plugins_benchmark.py:101` runs synchronous `list_all_plugins_status()`. **Fix**: Remove tab-switch toast; cache/background plugin scan. |
| **TUI Refresh Render (`160×45`)** | **58.3 ms** (`26.9 ms` at `80×24`) | **< 16 ms** | `data_sync.py:505-685` calls `table.clear()` and rebuilds all 5 `DataTable`s on every tick. **Fix**: Snapshot/row-key diffing + in-place `update_cell` when row order and column count match. |
| **CLI `monika --help` Startup** | **13,572 ms** (`2,513` modules imported) | **< 400 ms** | `main.py` and `subcommands/desks.py` eagerly import `monika.application.main`, `db`, `telegram_notifier`, and LangGraph at module top level. **Fix**: PEP 562 lazy `__getattr__` in `main.py` + deferred imports in subcommands. |
| **CLI `doctor --offline` / `status`** | **14,191 ms** / **13,864 ms** + 22 lines of stdout log spam | **< 1,500 ms**, **0 stdout log bleed** | `db.init_db()` runs `alembic upgrade head` and logs `INFO` to stdout on read-only CLI inspection commands. **Fix**: Read-only session helper without migration spam + quiet stdout logging. |

---

## 3. Goldfish Review Resolution Log

The specification was audited in parallel by three zero-context Goldfish subagents (`egm-design`, `egm-zoom-out`, `egm-implementation-readiness`). All findings have been resolved in this revision:

1. **`[CRITICAL - egm-design]` Emergency Halt Lockout During Pause**:
   - *Issue*: Morphing `#emergency-halt-btn` into `RESUME TRADING` when `isPaused` is true prevents triggering an Emergency Halt (and position liquidation) while paused.
   - *Resolution*: `#emergency-halt-btn` (`■ HALT`) stays permanently mounted and visible in `Header.tsx`. When `isPaused` or `isKilled` is active, `RESUME TRADING` renders as an adjacent, distinct button.
2. **`[CRITICAL - egm-design & egm-implementation-readiness]` Exact Repository File Paths & Disjoint Batch Ownership**:
   - *Issue*: Several panel/chart/CLI paths in Draft v1 used shorthand directory names and `theme.py` appeared in both Batch 5 and Batch 6.
   - *Resolution*: All file paths in §4 are verified against the exact repository tree (`frontend/src/components/panels/`, `frontend/src/components/charts/`, `frontend/src/components/ui/`, `src/monika/interfaces/cli/commands/`), and `src/monika/interfaces/cli/theme.py` is assigned exclusively to Batch 1.
3. **`[MAJOR - egm-design]` Web LCP < 1.5s Blocked by 14-Endpoint `fetchAll()`**:
   - *Resolution*: Included `frontend/src/store/dashboardStore.ts` in Batch 2 so critical L0 endpoints (`overview`, `positions`, `riskState`) resolve `loading: false` immediately while secondary analytics populate asynchronously.
4. **`[MAJOR - egm-zoom-out & egm-implementation-readiness]` Reuse Existing `fmt.*`, `react-markdown`, `Skeleton`, and Preserve `tests/test_cli.py` & `format_cases.json` Invariants**:
   - *Resolution*:
     - Do not alter `fmt.*` signatures or `USDJPY` 2-decimal parity tested by `tests/fixtures/format_cases.json`; instead, add `fmt.smcCondition` to `frontend/src/lib/formatters.ts` and replace raw `.toLocaleString()` / `.toLocaleTimeString()` calls in panels with existing `fmt.num`, `fmt.usd`, `fmt.price`, `fmt.utc`, `fmt.relativeTime`, and `fmt.localTooltip`.
     - Reuse installed `react-markdown` + `remark-gfm` (`frontend/package.json:21-23`) and `Skeleton.tsx`.
     - Use PEP 562 `__getattr__` in `src/monika/interfaces/cli/main.py` so `unittest.mock.patch("monika.interfaces.cli.main.init_db", ...)` in `tests/test_cli.py` continues to pass while `monika --help` avoids importing heavy modules.
     - Preserve exact test substrings `"AI TRADING AGENT STATUS"`, `"Open Real Positions"`, `"OPEN REAL POSITIONS"`, and `"OPEN PAPER POSITIONS"` in `daemon_ctrl.py`, and keep `"retro_vintage"` in `theme.py:THEMES` as an alias.

---

## 4. Disjoint Implementation Batches (Mapped to `UX-026` – `UX-090`)

### 4.1 Batch 1 — Design Tokens & Shared Formatting Foundations
**Disjoint File Set**:
- `design/tokens/monika-tokens.json` (plus generated outputs via `venv\Scripts\python.exe scripts/generate_design_tokens.py`)
- `frontend/src/lib/formatters.ts`
- `src/monika/interfaces/cli/formatters.py`
- `src/monika/interfaces/cli/theme.py`

**Exact Changes**:
1. **`frontend/src/lib/formatters.ts`**:
   - Keep all existing `fmt.*` methods (`fmt.usd`, `fmt.price`, `fmt.pct`, `fmt.num`, `fmt.compact`, `fmt.utc`, `fmt.relativeTime`, `fmt.localTooltip`) 100% compatible with `tests/fixtures/format_cases.json`.
   - Add `fmt.smcCondition(raw: unknown): string` to format SMC trigger payloads (`fvg_retest`, `liquidity_sweep`, `breakout_confirmation`, `mean_reversion`, or JSON strings `{"symbol": "XAUUSD", ...}`) into clean human-readable labels (`UX-067`).
2. **`src/monika/interfaces/cli/formatters.py`**:
   - Add `fmt_side(side: str) -> str` returning directional glyphs (`▲ BUY` / `▼ SELL`, or `^ BUY` / `v SELL` when `MONIKA_ASCII_ONLY=1`) so `NO_COLOR=1` preserves directional hierarchy (`UX-076`).
3. **`src/monika/interfaces/cli/theme.py`**:
   - Fix `LEDGER_BOX` (`line 74`) and ` get_ledger_box()` to inspect `os.environ.get("MONIKA_ASCII_ONLY") == "1"` and return `box.ASCII` when set, otherwise `box.ROUNDED` (`UX-078`).
   - Fix ` get_theme()` so `"swiss_precision_v5"`, `"obsidian"`, and legacy `"retro_vintage"` all resolve cleanly without `KeyError`.
   - Fix TUI CSS in `theme.py`:
     - `#status_bar` (`lines 564-571`): change from `height: 1; border-top: solid ...` (which leaves 0 content rows) to `height: 1; border: none; background: $surface; color: $text-muted; padding: 0 1;` (`UX-040`).
     - Replace hardcoded dark hex backgrounds (`#080C14`, `#1E293B`) in `TUI_CSS` with theme variables / light-mode overrides so `MONIKA_THEME=alabaster` achieves WCAG AA contrast (`UX-075`).

---

### 4.2 Batch 2 — Web Global Shell, Store, Navigation & UI Overlays
**Disjoint File Set**:
- `frontend/src/index.css`
- `frontend/src/App.tsx`
- `frontend/src/store/dashboardStore.ts`
- `frontend/src/components/layout/Header.tsx`
- `frontend/src/components/layout/BreadcrumbBar.tsx`
- `frontend/src/components/layout/GlobalStatusBar.tsx`
- `frontend/src/components/ui/CommandPalette.tsx`
- `frontend/src/components/ui/KeyboardShortcutsPanel.tsx`
- `frontend/src/components/ui/BootSequence.tsx`
- `frontend/src/components/ui/ConfirmModal.tsx`
- `frontend/src/components/ui/AuthModal.tsx`
- `frontend/src/components/ui/ErrorBoundary.tsx` (new component)

**Exact Changes**:
1. **`frontend/src/index.css`**:
   - Fix `--color-win-blue` (`line 202`): map to `var(--color-info)` (`#2563EB` / `#60A5FA`) instead of `var(--color-well)` (`UX-027`).
   - Add `.swiss-modal-scrim` and `tr.swiss-row-selected` (keeping `.retro-modal-scrim` and `tr.retro-row-selected` aliased so nothing breaks).
   - Replace the `<1200px` `display: none !important` blackout on `.header-telemetry-strip` with a compact responsive strip that keeps the Mode Pill (`◆ PAPER` / `■ LIVE`), WebSocket health indicator, and UTC clock visible at `1024×768` (`UX-047`).
   - Raise `<11px` font rules (`.header-status-cluster`, `.header-clock`, `.header-kbd-hint`) to `>= 11px` (`UX-048`) and ensure interactive buttons meet `min-height: 24px`.
2. **`frontend/src/store/dashboardStore.ts` & `frontend/src/App.tsx` (LCP < 1.5s & Shell Ergonomics)**:
   - **Two-Stage `fetchAll()` (`UX-037`)**: In `dashboardStore.ts:221-280`, await critical L0 endpoints (`overview`, `positions`, `riskState`, `systemStatus`) first and immediately set `loading: false, initialLoadComplete: true`, while firing secondary analytics (`factorAnalysis`, `analysisQuality`, `vix`, `tokenAudit`, etc.) non-blockingly in the background.
   - **Lazy-Load `CandlestickChart` (`UX-037`)**: In `App.tsx:27`, convert `CandlestickChart` to `React.lazy(() => import('./components/charts/CandlestickChart'))` wrapped in `<Suspense fallback={<SkeletonCard />}>`.
   - **ErrorBoundary (`UX-026`)**: Wrap chapter tab views in `<ErrorBoundary>` so any panel exception renders a clean recovery card without crashing the global Header or Kill Switch.
   - **Global Shortcuts (`UX-050`)**: Wire `[C]` to switch to `atelier:terminal` and `[R]` to call `fetchAll()` with a brief refresh toast.
   - **Prevent Stacked Modals (`UX-043`)**: When clicking `+ NEW ORDER` without an API key, open `AuthModal` *only* and open `ManualOrderDrawer` in the `onSuccess` callback of `AuthModal`.
   - **Macro Brief Markdown (`UX-057`)**: Render the Macro Brief drawer content in `App.tsx` using `<ReactMarkdown remarkPlugins={[remarkGfm]}>`.
3. **`frontend/src/components/layout/Header.tsx`**:
   - **Mode Pill Truth (`UX-041`)**: Accurately display `[ ◆ PAPER ]` when in paper mode (or default paper config) and `[ ■ LIVE ]` only when live trading is active.
   - **Pause vs. Halt Separation + Permanent Halt Button (`UX-041`, `egm-design`)**: Keep `#emergency-halt-btn` (`■ HALT`) permanently mounted. When `isPaused` is true (`!isKilled`), show `⏸ PAUSED` badge and an adjacent `RESUME` button. When `isKilled` is true, show `■ HALTED` badge and an adjacent `RESUME TRADING` button.
   - **Emergency Halt Position Count (`UX-044`, `D-04`)**: Include the active open position count (`positions.length`) in the Emergency Halt `ConfirmModal` warning text.
4. **UI Overlays (`AuthModal.tsx`, `CommandPalette.tsx`, `BootSequence.tsx`)**:
   - `AuthModal.tsx`: Add `Escape` listener, focus trap, and `role="dialog" aria-modal="true"` (`UX-049`, `UX-052`).
   - `CommandPalette.tsx`: Tokenize search query by whitespace (`query.trim().toLowerCase().split(/\s+/).every(...)`) so `"Risk Fortress"` matches `Risk & Margin Fortress`, and call `scrollIntoView({ block: 'nearest' })` on keyboard navigation (`UX-046`).
   - `BootSequence.tsx`: Reduce default duration to `< 180ms` (or skip if `sessionStorage.getItem('monika_booted')`), enforce `>= 11px` font size, and allow instant `Escape`/`Space`/`Click` dismiss (`UX-084`).

---

### 4.3 Batch 3 — Web Chapters I (`Capital`) & II (`Journal`)
**Disjoint File Set**:
- `frontend/src/components/panels/CockpitBar.tsx`
- `frontend/src/components/panels/MarketDataPanel.tsx`
- `frontend/src/components/panels/PositionsTable.tsx`
- `frontend/src/components/panels/SignalsTriggersPanel.tsx`
- `frontend/src/components/ui/ManualOrderDrawer.tsx`
- `frontend/src/components/charts/candlestick/ChartControlsToolbar.tsx`
- `frontend/src/components/charts/candlestick/ChartHud.tsx`
- `frontend/src/components/charts/IndicatorStudioPopover.tsx`
- `frontend/src/components/panels/AnalysisGrid.tsx`
- `frontend/src/components/panels/DecisionDossierModal.tsx`
- `frontend/src/components/panels/GraphVisualizerPanel.tsx`

**Exact Changes**:
1. **`MarketDataPanel.tsx` (`UX-026`, `UX-036`)**:
   - Guard `row.bid`, `row.ask`, `row.spread`, and `row.chgPct` against `null`/`undefined`/`NaN`: display `UNVERIFIED` / `—` instead of crashing on `.toLocaleString()` / `.toFixed()`.
   - Replace `new Date(ev.time).toLocaleTimeString(...) + ' UTC'` (`line 160`) with `fmt.utc(ev.time)`.
   - Raise `10px` badges to `11px`.
2. **`CockpitBar.tsx` (`UX-042`, `UX-051`, `UX-053`, `UX-066`)**:
   - **Remove Fake `$10,000` Offline Fallback (`UX-053`)**: When backend/telemetry is offline and no verified account snapshot exists, render `UNVERIFIED` / `—` for Equity, Net Daily P&L, Drawdown, and Margin, and show `■ OFFLINE · UNVERIFIED` instead of green `■ ACTIVE ENGINE`.
   - **Bounded Initial Load Grace Period (`UX-042`, `UX-051`)**: Suppress the red `STALE TELEMETRY — REALTIME STREAM DISCONNECTED` banner during the first `2.0s` while initial REST/WS handshake is in flight. Once settled (or after `2.0s` timeout if offline), render the elevated high-contrast banner with an interactive `[ Retry Now ]` button.
   - **Paper Mode Ledger Truth & 28px Display Numeral (`UX-041`, `UX-066`, `D-06`)**: Sync Paper Simulation Ledger unrealized P&L and daily P&L with open paper positions / `riskState`, and style Net Daily P&L at `28px` bold `tabular-nums` in a recessed well.
3. **`PositionsTable.tsx`, `SignalsTriggersPanel.tsx`, `ChartControlsToolbar.tsx`, `ChartHud.tsx`, `IndicatorStudioPopover.tsx`**:
   - Pin the rightmost `Actions` column (`position: sticky; right: 0; background: var(--bg-surface)`) at `<1280px` in `PositionsTable.tsx` (`UX-054`) and `SignalsTriggersPanel.tsx` (`UX-055`) so `CLOSE`/`EDIT` and `APPROVE` buttons never clip at `1024×768`.
   - Format `SignalsTriggersPanel.tsx` trigger conditions with `fmt.smcCondition()` (`UX-067`) and timestamps with `fmt.relativeTime()` + `title={fmt.localTooltip()}` (`D-02`).
   - Raise `<11px` fonts and `<24px` button heights across `PositionsTable.tsx`, `ChartControlsToolbar.tsx`, `ChartHud.tsx`, and `IndicatorStudioPopover.tsx`.
4. **Chapter II `Journal` (`AnalysisGrid.tsx`, `DecisionDossierModal.tsx`, `GraphVisualizerPanel.tsx`)**:
   - `AnalysisGrid.tsx`: Fix the invisible `DOSSIER` button (`UX-027`) with explicit high-contrast tokens (`color: var(--text-primary)`, `background: var(--bg-elevated)`, `border: 1px solid var(--border-default)`), `min-height: 24px`.
   - `DecisionDossierModal.tsx`: Translate all 15+ Indonesian strings to English (`UX-056`), render Markdown brief with `<ReactMarkdown remarkPlugins={[remarkGfm]}>` (`UX-057`), and fix Confluence Score scale (`8/10` when `score <= 10` instead of `8/100`, `UX-058`).
   - `GraphVisualizerPanel.tsx`: Add `ConfirmModal` before `RUN CYCLE` (`UX-059`), replace `alert()` with in-app toast, raise SVG `<text>` to `>= 11px`, and widen status badge rect to `68px` so `PENDING` fits cleanly.

---

### 4.4 Batch 4 — Web Chapters III (`Risk`), IV (`Lab`) & V (`Atelier`)
**Disjoint File Set**:
- `frontend/src/components/panels/RiskPanel.tsx`
- `frontend/src/components/charts/FactorHeatmap.tsx`
- `frontend/src/components/charts/EquityChart.tsx`
- `frontend/src/components/ui/AnalogDial.tsx`
- `frontend/src/components/panels/BenchmarkPanel.tsx`
- `frontend/src/components/panels/TokenAuditPanel.tsx`
- `frontend/src/components/panels/BacktestPanel.tsx`
- `frontend/src/components/panels/ConfigEditorPanel.tsx`
- `frontend/src/components/panels/config/ConfigSection.tsx`
- `frontend/src/components/panels/PluginManagerPanel.tsx`
- `frontend/src/components/panels/TerminalPanel.tsx`
- `frontend/src/components/panels/SystemPanel.tsx`
- `frontend/src/components/panels/SessionBrowserPanel.tsx`
- `frontend/src/components/panels/AgentChatPanel.tsx`
- `src/monika/interfaces/dashboard/routes/websocket.py`

**Exact Changes**:
1. **Chapter III `Risk` (`RiskPanel.tsx`, `FactorHeatmap.tsx`, `EquityChart.tsx`, `AnalogDial.tsx`)**:
   - `RiskPanel.tsx`: Fail closed to `UNVERIFIED` / `—` and `■ TELEMETRY OFFLINE — RISK UNVERIFIED` when `riskData === null` or offline (`UX-028`), and wrap `RESUME TRADING` in `ConfirmModal`.
   - `FactorHeatmap.tsx`: Replace hardcoded dark `rgba()` fills with theme-aware CSS variables for Light mode contrast (`UX-060`), and show `[ STATIC BASELINE ESTIMATE — NOT LIVE ROLLING CORRELATION ]` badge when `isLive === false` (`UX-062`).
   - `EquityChart.tsx`: Add explicit non-zero YAxis domain padding (`[min - Math.max(100, min * 0.01), max + Math.max(100, max * 0.01)]`) when `min === max` so flat `$100,000` equity series render a crisp horizontal baseline instead of a blank chart (`UX-061`).
   - `AnalogDial.tsx`: Add `marginTop: '4px'` between numeric readout and label.
2. **Chapter IV `Lab` (`BenchmarkPanel.tsx`, `TokenAuditPanel.tsx`, `BacktestPanel.tsx`)**:
   - `BenchmarkPanel.tsx`: Translate all Indonesian strings to English (`UX-063`), use `<Card>` containers, and make model family headers keyboard-accessible `<button aria-expanded={...}>` with compact default summary rows.
   - `TokenAuditPanel.tsx`: Replace raw `.toLocaleString()` with `fmt.num()` (`360,750`, `UX-064`), fix Context Headroom math so `0` used tokens displays `100.0%` remaining (`UX-065`), and use a symmetric 3×2 KPI grid that fits `1024×768`.
   - `BacktestPanel.tsx`: Replace `$${trade.entry_price.toFixed(2)}` with `fmt.price(trade.entry_price, symbol)` without `$` prefix (`UX-068`), add `<label htmlFor>`, and add `[ HISTORICAL SANDBOX SIMULATION ]` badge.
3. **Chapter V `Atelier` (`ConfigSection.tsx`, `PluginManagerPanel.tsx`, `TerminalPanel.tsx`, `SystemPanel.tsx`, `SessionBrowserPanel.tsx`, `AgentChatPanel.tsx`, `websocket.py`)**:
   - `ConfigSection.tsx`: Require `ConfirmModal` when unchecking `paper_trading.enabled` (`UX-029`).
   - `websocket.py`: Wrap `await websocket.send_text(buffered)` (`lines 1026-1031`) in `try ... except (WebSocketDisconnect, ConnectionResetError, RuntimeError): break` (`UX-030`).
   - `PluginManagerPanel.tsx`: Fix dark-on-dark sub-tab buttons (`Installed`, `Marketplace Catalog`, `Custom Local`) using `color: var(--text-primary)` / `var(--text-secondary)` and `background: var(--bg-elevated)` (`UX-045`), raise `<11px` fonts to `>= 11px`, translate Indonesian strings to English, and replace `alert()`/`confirm()` (`UX-069`).
   - `TerminalPanel.tsx`: Add `[ HOST PTY SHELL — COMMANDS EXECUTE ON LOCAL MACHINE ]` caution pill and fix Light mode ANSI yellow contrast.
   - `SystemPanel.tsx`, `SessionBrowserPanel.tsx`, `AgentChatPanel.tsx`: Add `ONLINE`/`OFFLINE` text badges alongside status dots (`UX-070`), use `fmt.utc()` in `SessionBrowserPanel.tsx`, and add clickable starter prompt chips + `>=11px` font in `AgentChatPanel.tsx`.

---

### 4.5 Batch 5 — Textual TUI Overhaul (`src/monika/interfaces/cli/tui_app/` & `overlays/`)
**Disjoint File Set**:
- `src/monika/interfaces/cli/tui_app/dashboard.py`
- `src/monika/interfaces/cli/tui_app/widgets.py`
- `src/monika/interfaces/cli/tui_app/mixins/navigation.py`
- `src/monika/interfaces/cli/tui_app/mixins/data_sync.py`
- `src/monika/interfaces/cli/tui_app/mixins/plugins_benchmark.py`
- `src/monika/interfaces/cli/overlays/command_palette.py` (or new `help_modal.py` in `overlays/`)

**Exact Changes**:
1. **`widgets.py` (`LiveTickerBanner`, `UX-031`)**:
   - Remove the redundant line 1 title (`MONIKA // AUTONOMOUS TRADING ENGINE`, already rendered in Textual `Header`) so the L0 safety telemetry (`Mode: ◆ [PAPER·AUTO] · Equity: $100,000.00 · Daily PnL: +$4,250.50 · Kill Gate: ARMED · System: HEALTHY`) renders on line 1 and is never clipped at `80×24`, `100×30`, or `120×40`.
2. **`dashboard.py` & `navigation.py` (`UX-032`, `UX-038`, `UX-077`)**:
   - Place `Binding("f9", "emergency_kill", "Halt/Kill")` and `Binding("f8", "toggle_pause", "Pause")` first in `BINDINGS` so they are never truncated at `80×24` (`UX-032`).
   - Align keys `1`–`5` with `DESIGN.md` §4: `1`=Overview, `2`=Analysis, `3`=Risk, `4`=Performance, `5`=Plugins (`UX-077`).
   - Remove `self.notify(...)` from `navigation.py:164` on tab switch (`UX-038`), cutting tab-switch latency from `463.9 ms` to `< 50 ms`.
   - Escape literal bracket hints (`\[t]`, `\[i]`, `\[r]`, `\[p]`) using `rich_escape_brackets` (`from monika.interfaces.cli.formatters import rich_escape_brackets`).
3. **`data_sync.py` & `plugins_benchmark.py` (`UX-033`, `UX-038`, `UX-074`, `UX-083`)**:
   - Compact `#risk_table` column widths at `<100` cols so `Status` (`PASS`/`FAIL`) is 100% visible at `80×24` (`UX-033`), and adjust `#positions_table` compact threshold so `PnL` is visible at `100×30` and `120×40`.
   - Format PnL using `fmt_usd(pnl, signed=True)` (`−$25.50` instead of `$-25.50`, `UX-083`) and Side using `fmt_side(side)` (`▲ BUY` / `▼ SELL` for `NO_COLOR=1`).
   - Right-align numeric cells with `Text(..., justify="right")`.
   - Cache snapshot hashes / ordered row-key tuples per table in `data_sync.py` so unchanged tables skip `table.clear()` + rebuild, and fixed-row tables update cells in-place via `update_cell`, dropping refresh render time below `< 16 ms` (`UX-074`).
   - Cache `list_all_plugins_status()` in `plugins_benchmark.py` so switching to Plugins tab does not block the UI loop.
4. **Help Modal (`overlays/`)**:
   - Render a clean `ModalScreen` on `F1` / `:help` instead of dumping 20 lines into `#activity_log`.

---

### 4.6 Batch 6 — Rich CLI Overhaul (`src/monika/interfaces/cli/`)
**Disjoint File Set**:
- `src/monika/interfaces/cli/main.py`
- `src/monika/interfaces/cli/commands/daemon_ctrl.py`
- `src/monika/interfaces/cli/commands/inspect_ctrl.py`
- `src/monika/interfaces/cli/commands/auth_ctrl.py`
- `src/monika/interfaces/cli/commands/config_ctrl.py`
- `src/monika/interfaces/cli/commands/benchmark_ctrl.py`
- `src/monika/interfaces/cli/subcommands/__init__.py`
- `src/monika/interfaces/cli/subcommands/desks.py`

**Exact Changes**:
1. **`main.py` & `subcommands/desks.py` (`monika --help` < 400 ms & Test Compatibility, `UX-034`, `UX-039`)**:
   - Defer heavy imports (`monika.application.main`, `monika.infrastructure.database.db`, `telegram_notifier`, `team_compiler`) via PEP 562 module `__getattr__(name)` in `main.py` and function-local imports in `desks.py`. This keeps `monika.interfaces.cli.main.{init_db, get_session, TradingAgent, acquire_single_instance_lock, run_startup_checks, load_all_config}` patchable by `tests/test_cli.py` while cutting `monika --help` from `13,572 ms` to `< 400 ms`!
   - Remove read-only inspection commands (`status`, `positions`) from `DAEMON_CLIENT_COMMANDS` auto-spawn in `main.py:142` (preserving `ensure_daemon_running` and `--no-daemon`/`--standalone` flags for `tests/test_cli.py:1055-1107`) (`UX-034`).
   - Override `ArgumentParser.error()` to render a styled Rich error panel with closest-command suggestions.
2. **Silence Stdout Log & Alembic Bleed on CLI Inspection (`UX-082`)**:
   - Set console log level to `WARNING` (on `stderr`) during CLI inspection commands and read SQLite/DB state without invoking programmatic `alembic upgrade head` on read-only queries (`status`, `positions`, `sessions`, `logs`, `doctor --offline`).
3. **`daemon_ctrl.py` (`UX-035`)**:
   - Preserve exact headers `"AI TRADING AGENT STATUS"`, `"Open Real Positions"`, `"OPEN REAL POSITIONS"`, and `"OPEN PAPER POSITIONS"` (required by `tests/test_cli.py:96-97, 212-213`).
   - Add the L0 Safety Hero line (`Mode: [◆ PAPER] / [■ LIVE] · Kill Switch: ARMED / HALTED · Equity · Daily P&L`) to `monika status`, gracefully catching `OperationalError` on uninitialized DBs to display `UNVERIFIED · NO SNAPSHOT`.
4. **Responsive `<80` Column Layouts (`inspect_ctrl.py`, `auth_ctrl.py`, `config_ctrl.py`, `benchmark_ctrl.py`, `desks.py`)**:
   - `inspect_ctrl.py` (`doctor --offline`): At `< 80` cols, compact `Category`/`Component` so `Message` never collapses to 0-width (`││`).
   - `desks.py` (`desks list`): At `< 90` cols, use compact headers/columns so headers never wrap into 1-char vertical slices.
   - `auth_ctrl.py` (`auth status`) & `config_ctrl.py` (`plugin list`): Adjust column widths so `Provider`, `Tier`, and `Capabilities` do not truncate at 80 cols.
   - `benchmark_ctrl.py` (`benchmark leaderboard`): Render a styled Rich empty-state panel with next-step guidance when 0 benchmark runs exist.

---

## 5. Verification & Gate Plan

Every implementation batch will be verified against:
1. **Static & Type Gates**:
   - `npm run lint` (`oxlint`, 0 warnings, 0 errors)
   - `npm run build` (`tsc -b && vite build`)
   - `venv\Scripts\python.exe -m ruff check .` & `ruff format --check`
   - `venv\Scripts\lint-imports.exe` (4/4 architectural contracts kept)
   - `npx pyright` (0 errors)
   - `venv\Scripts\python.exe scripts/generate_design_tokens.py --check`
   - `venv\Scripts\python.exe scripts/generate_ast_docs.py --check`
2. **Automated Test Suite**:
   - Targeted CLI/TUI/Token tests (`pytest tests/cli/ tests/test_cli.py tests/interfaces/test_design_token_drift.py -q`) after each batch; full test suite (`venv\Scripts\python.exe -m pytest tests -q -m "not live and not network"`) before final completion.
3. **Full Empirical Re-Capture & Performance Verification (Phase 5)**:
   - Re-run Web, TUI, and CLI capture harnesses into `scratch/ux/captures/after/` and performance harnesses into `scratch/ux/perf/after.md`.
   - Run a fresh zero-context Flash audit on `scratch/ux/captures/after/` to confirm 0 open S0/S1 findings and verify every performance target (§2).
