# ==============================================================================
# File: interfaces/cli/tui_app/controllers/navigation.py
# Description: Tab navigation, responsive width budget, and theme controller
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
from typing import Any

from textual import events
from textual.widgets import DataTable, TabbedContent

from monika.interfaces.cli.theme import THEMES, build_tui_css

logger = logging.getLogger("TradingAgent.TUI")

TAB_ORDER = [
    "tab_overview",
    "tab_analysis",
    "tab_signals",
    "tab_risk",
    "tab_performance",
    "tab_market",
    "tab_plugins",
    "tab_benchmark",
    "tab_chat",
]


class TuiNavigationController:
    """Handles tab switching, resize width-budget layout, and dynamic theme swaps."""

    def __init__(self, app: Any) -> None:
        self.app = app

    def is_input_focused(self) -> bool:
        try:
            from textual.widgets import Input, TextArea

            return isinstance(self.app.focused, (Input, TextArea))
        except ImportError:
            from textual.widgets import Input

            return isinstance(self.app.focused, Input)

    def handle_resize(self, event: events.Resize) -> None:
        from monika.interfaces.cli.width_budget import ColumnSpec, compute_progressive_width_budget

        self.app.terminal_width = event.size.width
        self.app._refresh_status_bar()
        pos_budget = compute_progressive_width_budget(
            terminal_width=event.size.width,
            columns=[
                ColumnSpec("id", "ID", min_width=4, max_width=8, priority=3, flex=1),
                ColumnSpec("type", "Type", min_width=5, max_width=8, priority=2, flex=1),
                ColumnSpec("symbol", "Symbol", min_width=7, max_width=12, priority=1, flex=1),
                ColumnSpec("side", "Side", min_width=5, max_width=8, priority=1, flex=1),
                ColumnSpec("lots", "Lots", min_width=5, max_width=8, priority=1, flex=1),
                ColumnSpec("entry", "Entry", min_width=8, max_width=14, priority=1, flex=1),
                ColumnSpec("sl", "SL", min_width=7, max_width=12, priority=3, flex=1),
                ColumnSpec("tp", "TP", min_width=7, max_width=12, priority=3, flex=1),
                ColumnSpec("pnl", "PnL", min_width=7, max_width=12, priority=1, flex=1),
            ],
        )
        sig_budget = compute_progressive_width_budget(
            terminal_width=event.size.width,
            columns=[
                ColumnSpec("id", "ID", min_width=4, max_width=8, priority=3, flex=1),
                ColumnSpec("symbol", "Symbol", min_width=7, max_width=12, priority=1, flex=1),
                ColumnSpec("side", "Side", min_width=5, max_width=8, priority=1, flex=1),
                ColumnSpec("confidence", "Confidence", min_width=6, max_width=12, priority=2, flex=1),
                ColumnSpec("price", "Price", min_width=8, max_width=14, priority=1, flex=1),
                ColumnSpec("sl", "SL", min_width=7, max_width=12, priority=3, flex=1),
                ColumnSpec("tp", "TP", min_width=7, max_width=12, priority=3, flex=1),
                ColumnSpec("status", "Status", min_width=8, max_width=16, priority=1, flex=1),
                ColumnSpec("timestamp", "Timestamp", min_width=10, max_width=20, priority=3, flex=2),
            ],
        )
        new_narrow = "sl" not in pos_budget or event.size.width < 130
        try:
            panels = self.app.query_one("#main_panels")
            if event.size.width < 100:
                panels.add_class("stacked-panels")
            else:
                panels.remove_class("stacked-panels")
        except Exception as exc:
            logger.debug("TUI resize layout update skipped: %s", exc)

        if getattr(self.app, "_positions_narrow_mode", None) != new_narrow:
            self.app._positions_narrow_mode = new_narrow
            try:
                table = self.app.query_one("#positions_table", DataTable)
                table.clear(columns=True)
                if new_narrow:
                    table.add_columns("Symbol", "Side", "Lots", "Entry", "PnL")
                else:
                    table.add_columns("ID", "Type", "Symbol", "Side", "Lots", "Entry", "SL", "TP", "PnL")
                sig_table = self.app.query_one("#signals_table", DataTable)
                for col, width_val in zip(sig_table.columns.values(), sig_budget.values()):
                    col.width = width_val
                if self.app.is_running:
                    self.app._track_task(asyncio.create_task(self.app.refresh_data()))
            except Exception as exc:
                logger.debug("TUI interval column resize skipped: %s", exc)

    def cycle_tab(self, step: int) -> None:
        if self.is_input_focused():
            return
        tabs = self.app.query_one("#main_tabs", TabbedContent)
        if tabs.active in TAB_ORDER:
            next_idx = (TAB_ORDER.index(tabs.active) + step) % len(TAB_ORDER)
            tabs.active = TAB_ORDER[next_idx]

    def switch_to(self, tab_id: str, force: bool = False) -> None:
        if not force and self.is_input_focused():
            return
        try:
            self.app.query_one("#main_tabs", TabbedContent).active = tab_id
            if tab_id == "tab_plugins" and self.app.is_running:
                self.app._track_task(asyncio.create_task(self.app.refresh_plugins_table()))
            elif tab_id == "tab_benchmark" and self.app.is_running:
                self.app._track_task(asyncio.create_task(self.app.refresh_benchmark_table()))
        except Exception as exc:
            logger.debug("TUI tab change refresh skipped (%s): %s", tab_id, exc)

    def handle_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        if not getattr(self.app, "_tabs_mounted", False):
            self.app._tabs_mounted = True
            return
        label = event.tab.label_text if hasattr(event.tab, "label_text") and event.tab.label_text else "TAB"
        if event.tab.id == "tab_plugins":
            self.app._track_task(asyncio.create_task(self.app.refresh_plugins_table()))
        elif event.tab.id == "tab_benchmark":
            self.app._track_task(asyncio.create_task(self.app.refresh_benchmark_table()))
        if not getattr(self.app, "is_running", False):
            try:
                self.app.notify(f"Switched to [{label.upper()}] workspace", title="MONIKA TUI", timeout=1.5)
            except Exception as exc:
                logger.debug("TUI mode toggle notify skipped: %s", exc)

    def set_theme(self, theme_name: str, persist: bool = True) -> bool:
        norm_name = theme_name.strip().lower().replace("-", "_")
        if norm_name not in THEMES:
            return False
        self.app.theme_pack = THEMES[norm_name]
        try:
            new_css = build_tui_css(self.app.theme_pack)
            if hasattr(self.app, "stylesheet") and hasattr(self.app.stylesheet, "add_source"):
                self.app.stylesheet.add_source(new_css)
                if hasattr(self.app, "refresh_css"):
                    self.app.refresh_css()
        except Exception as e:
            logger.debug("[TUI] Dynamic CSS reload: %s", e)

        try:
            from monika.interfaces.cli.analysis_tree import AnalysisCycleTree

            self.app.query_one("#cycle_tree", AnalysisCycleTree).set_theme(self.app.theme_pack)
        except Exception as exc:
            logger.debug("TUI cycle_tree theme update skipped: %s", exc)

        try:
            self.app._refresh_status_bar()
            if self.app.is_running:
                self.app._track_task(asyncio.create_task(self.app.refresh_data()))
        except Exception as exc:
            logger.debug("TUI post-theme data refresh skipped: %s", exc)

        if persist:
            try:
                from monika.interfaces.cli.theme import persist_theme_to_settings

                persist_theme_to_settings(norm_name)
            except Exception as pe:
                logger.debug("[TUI] Persist theme error: %s", pe)
        return True
