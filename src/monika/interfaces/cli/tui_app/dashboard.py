# ==============================================================================
# File: interfaces/cli/tui_app/dashboard.py
# Description: Core TradingDashboard App using explicit composition controllers
# ==============================================================================

from __future__ import annotations

import asyncio
import os
import time
from typing import Any, ClassVar, Dict, Optional, Set

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.suggester import SuggestFromList
from textual.widgets import DataTable, Footer, Header, Input, RichLog, Static, TabbedContent, TabPane

from monika.core.config.settings import load_settings
from monika.interfaces.cli.analysis_tree import AnalysisCycleTree
from monika.interfaces.cli.busy_input import BusyInputBuffer, InputDelivery
from monika.interfaces.cli.theme import ThemePack, build_tui_css, get_theme
from monika.interfaces.cli.tui_app.constants import COMMAND_SUGGESTIONS, DEFAULT_API_URL
from monika.interfaces.cli.tui_app.controllers import (
    TuiActionDispatcher,
    TuiDataSyncController,
    TuiNavigationController,
    TuiPluginsBenchmarkController,
    TuiStateStore,
    TuiWsClient,
)
from monika.interfaces.cli.tui_app.widgets import LiveTickerBanner, StatusBar


class TradingDashboard(App):
    """Rich terminal dashboard composed of dedicated state, WS, sync, navigation, and action controllers."""

    TITLE = "MONIKA — Autonomous Trading Harness"

    BINDINGS = [
        Binding("f9", "emergency_kill_force", "Halt/Kill", show=True),
        Binding("f8", "toggle_pause_force", "Pause", show=True),
        Binding("q", "quit", "Quit", show=True),
        Binding("f1", "help", "Help", show=True),
        Binding("1", "tab_overview", "1:Overview", show=True),
        Binding("2", "tab_analysis", "2:Analysis", show=True),
        Binding("3", "tab_risk", "3:Risk", show=True),
        Binding("4", "tab_performance", "4:Perf", show=True),
        Binding("5", "tab_plugins", "5:Plugins", show=True),
        Binding("6", "tab_signals", "Signals", show=False),
        Binding("7", "tab_chat", "Chat", show=False),
        Binding("8", "tab_market", "Market", show=False),
        Binding("9", "tab_benchmark", "Benchmark", show=False),
        Binding("b", "tab_benchmark", "Benchmark", show=False),
        Binding("f10", "force_quit", "Quit", show=False),
        Binding("f2", "tab_overview", "Desk", show=False),
        Binding("f3", "tab_analysis", "Intel", show=False),
        Binding("f4", "tab_performance", "Perf", show=False),
        Binding("f5", "tab_chat", "Chat", show=False),
        Binding("f6", "tab_plugins", "Plugins", show=False),
        Binding("f7", "tab_market", "Market", show=False),
        Binding("tab", "switch_tab", "Next Tab", show=False),
        Binding("shift+tab", "prev_tab", "Prev Tab", show=False),
        Binding("p", "toggle_pause", "Pause Trading", show=False),
        Binding("k", "emergency_kill", "Emergency Kill Switch", show=False),
        Binding("c", "chat", "Chat Mode", show=False),
        Binding("r", "refresh", "Refresh", show=False),
        Binding("t", "toggle_plugin", "Toggle ON/OFF", show=False),
        Binding("i", "install_plugin", "Install Plugin", show=False),
        Binding("colon", "focus_input", "Command Bar", show=False),
        Binding("escape", "blur_input", "Unfocus Bar", show=False),
        Binding("ctrl+c", "force_quit", "Quit", show=False),
        Binding("ctrl+p", "command_palette", "Command Palette", show=False),
        Binding("alt+up", "dequeue", "Dequeue Buffer", show=False),
        Binding("question_mark", "help", "Help", show=False),
    ]

    CSS: ClassVar[str] = ""

    def __init__(
        self,
        api_url: str = DEFAULT_API_URL,
        api_key: Optional[str] = None,
        refresh_interval: int = 5,
        standalone: bool = False,
        theme_name: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key or os.getenv("DASHBOARD_API_KEY", "")
        self.refresh_interval = refresh_interval
        self.standalone = standalone

        if not theme_name:
            try:
                cfg = load_settings()
                theme_name = cfg.get("ui", {}).get("theme", "obsidian")
            except Exception:
                theme_name = "obsidian"
        self.theme_pack: ThemePack = get_theme(theme_name)
        TradingDashboard.CSS = build_tui_css(self.theme_pack)

        self.busy_buffer = BusyInputBuffer(default_mode=InputDelivery.STEER, delivery_mode="one-at-a-time")
        self.state_store = TuiStateStore()
        self._start_time = time.time()
        self._seen_activity_ids = self.state_store.seen_activity_ids
        self._seen_analysis_ids: Set[Any] = set()
        self._background_tasks: Set[asyncio.Task[Any]] = set()
        self._ws_status = self.state_store.ws_status
        self._ws_task: Optional[asyncio.Task[Any]] = None
        self._quotes = self.state_store.quotes
        self._cached_tokens = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._cost_usd = 0.0
        self._context_used = 0
        self._context_max = 200000
        self._cache_hit_rate = 0.0
        self._budget_tier = "UNVERIFIED"
        self._pnl_history = self.state_store.pnl_history
        self._vix_history = self.state_store.vix_history
        self.kill_switch = False
        self.system_paused = False
        self.auto_execute = False
        self.daily_pnl = 0.0
        self.daily_pnl_pct: Optional[float] = None
        self.vix: Optional[float] = None
        self.equity: Optional[float] = None
        self.real_count = 0
        self.paper_count = 0
        self._tabs_mounted = False
        self._refresh_lock = asyncio.Lock()
        self._inline_chat_agent: Optional[Any] = None
        self.terminal_width = 100
        self._positions_narrow_mode = False
        self._risk_narrow_mode = False
        self._last_table_snapshots: Dict[str, Any] = {}

        self.ws_client = TuiWsClient(self)
        self.sync_ctrl = TuiDataSyncController(self)
        self.action_ctrl = TuiActionDispatcher(self)
        self.nav_ctrl = TuiNavigationController(self)
        self.pb_ctrl = TuiPluginsBenchmarkController(self)

    def _track_task(self, task: asyncio.Task[Any]) -> asyncio.Task[Any]:
        self._background_tasks.add(task)

        def _on_done(t: asyncio.Task[Any]) -> None:
            self._background_tasks.discard(t)
            if not t.cancelled():
                exc = t.exception()
                if exc is not None:
                    self.ws_client.safe_write_log(f"[red]\\[TASK ERROR] {exc}[/]")

        task.add_done_callback(_on_done)
        return task

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield LiveTickerBanner(id="ticker")
        with TabbedContent(id="main_tabs"):
            with TabPane("1:Overview", id="tab_overview"):
                yield Horizontal(
                    Vertical(
                        Static("OPEN POSITIONS (LIVE & SIMULATED)", classes="panel_title"),
                        DataTable(id="positions_table", zebra_stripes=True),
                        id="positions_container",
                    ),
                    Vertical(
                        Static("TELEGRAPH DISPATCH & AUDIT LOG", classes="panel_title"),
                        RichLog(id="activity_log", wrap=True, highlight=True, markup=True, max_lines=1000),
                        id="activity_container",
                    ),
                    id="main_panels",
                )
            with TabPane("2:Analysis", id="tab_analysis"):
                yield Horizontal(
                    Vertical(
                        Static("MULTI-AGENT PIPELINE EXECUTION TREE", classes="panel_title"),
                        AnalysisCycleTree(theme=self.theme_pack, id="cycle_tree"),
                        id="analysis_container",
                    ),
                    Vertical(
                        Static("ANALYSIS PIPELINE & ARBITRATION AUDIT", classes="panel_title"),
                        RichLog(id="analysis_detail_log", wrap=True, highlight=True, markup=True, max_lines=1000),
                        id="analysis_log_container",
                    ),
                    id="analysis_horizontal",
                )
            with TabPane("3:Signals", id="tab_signals"):
                yield Vertical(
                    Static("REAL-TIME MT5 SIGNALS & REASONING AUDIT", classes="panel_title"),
                    DataTable(id="signals_table", zebra_stripes=True),
                    id="signals_container",
                )
            with TabPane("4:Risk", id="tab_risk"):
                yield Vertical(
                    Static("LIVE RISK MONITORING & CIRCUIT BREAKERS", classes="panel_title"),
                    DataTable(id="risk_table", zebra_stripes=True),
                    id="risk_container",
                )
            with TabPane("5:Perf", id="tab_performance"):
                yield Horizontal(
                    Vertical(
                        Static("PERFORMANCE METRICS & PNL CURVE", classes="panel_title"),
                        Static(id="perf_sparkline"),
                        id="perf_left_container",
                    ),
                    Vertical(
                        Static("QUANTITATIVE EVALUATION LEDGER", classes="panel_title"),
                        DataTable(id="perf_table", zebra_stripes=True),
                        id="perf_right_container",
                    ),
                    id="perf_horizontal",
                )
            with TabPane("6:Market", id="tab_market"):
                yield Horizontal(
                    Vertical(
                        Static("MACRO CALENDAR & SENTIMENT", classes="panel_title"),
                        DataTable(id="market_table", zebra_stripes=True),
                        id="market_macro_container",
                    ),
                    Vertical(
                        Static("CENTRAL BANK & YIELD CURVE", classes="panel_title"),
                        DataTable(id="market_rates_table", zebra_stripes=True),
                        id="market_rates_container",
                    ),
                    id="market_horizontal",
                )
            with TabPane("7:Plugins", id="tab_plugins"):
                yield Vertical(
                    Static(
                        "PLUG-IN HARNESS & MARKETPLACE LEDGER (Press \\[t] to toggle ON/OFF, \\[i] to install via pip)",
                        classes="panel_title",
                    ),
                    DataTable(id="plugins_table", zebra_stripes=True),
                    id="plugins_container",
                )
            with TabPane("8:Benchmark", id="tab_benchmark"):
                yield Vertical(
                    Static(
                        "LLM MODEL LAB & BENCHMARK LEADERBOARD (Press \\[b] to view, \\[r] to refresh)",
                        classes="panel_title",
                    ),
                    DataTable(id="benchmark_table", zebra_stripes=True),
                    id="benchmark_container",
                )
            with TabPane("9:Chat", id="tab_chat"):
                yield Vertical(
                    Static("INTERACTIVE DESK CONSOLE (Press 'c' for full screen)", classes="panel_title"),
                    RichLog(id="inline_chat_log", wrap=True, highlight=True, markup=True, max_lines=1000),
                    id="chat_tab_container",
                )
        yield Input(
            id="cmd_input",
            placeholder="Commands: [s]tatus [p]ause [res]ume [k]ill [c]hat [r]efresh [plugin] [config] [theme] [steer] [queue] [help] [q]uit",
            suggester=SuggestFromList(COMMAND_SUGGESTIONS + ["plugin", "plugins", "install"], case_sensitive=False),
        )
        yield StatusBar(id="status_bar")
        yield Footer()

    async def on_mount(self) -> None:
        if getattr(self, "size", None) and self.size.width > 0:
            self.terminal_width = self.size.width
        table = self.query_one("#positions_table", DataTable)
        table.clear(columns=True)
        self._positions_narrow_mode = self.terminal_width < 130
        if self._positions_narrow_mode:
            table.add_columns("Symbol", "Side", "Lots", "Entry", "PnL")
        else:
            table.add_columns("ID", "Type", "Symbol", "Side", "Lots", "Entry", "SL", "TP", "PnL")

        self.query_one("#signals_table", DataTable).add_columns(
            "ID", "Symbol", "Side", "Confidence", "Price", "SL", "TP", "Status", "Timestamp"
        )
        risk_table = self.query_one("#risk_table", DataTable)
        risk_table.add_columns("Risk Metric", "Current Value", "Safety Threshold", "Status")
        risk_table.add_row("22-Point Risk Scorecard", "AWAITING SYNC", "Live /api/v1/risk/scorecard", "UNVERIFIED")

        perf_table = self.query_one("#perf_table", DataTable)
        perf_table.add_columns("Metric", "Value", "Benchmark / Limit")
        perf_table.add_row("Graduation Metrics", "—", "Awaiting sync")

        market_table = self.query_one("#market_table", DataTable)
        market_table.add_columns("Time", "Currency", "Macro Event", "Impact", "Forecast", "Actual")
        market_table.add_row("—", "—", "Awaiting live macro calendar sync...", "—", "—", "—")

        rates_table = self.query_one("#market_rates_table", DataTable)
        rates_table.add_columns("Benchmark", "Rate / Yield", "Spread / Bias", "Outlook")
        rates_table.add_row("Macro Rates", "—", "Awaiting sync", "UNVERIFIED")

        t = self.theme_pack
        self.query_one("#activity_log", RichLog).write(
            f"[bold {t.accent}]\\[INITIALIZATION][/] Monika Terminal TUI Active (Theme: {t.name})"
        )
        self.query_one("#analysis_detail_log", RichLog).write(
            f"[dim {t.muted}]Analysis pipeline ready for cycle execution stream...[/]"
        )
        self.query_one("#inline_chat_log", RichLog).write(
            f"[bold {t.accent}]\\[DESK CONSOLE][/] Monika Autonomous AI Desk Console Ready.\n"
        )

        plugins_table = self.query_one("#plugins_table", DataTable)
        plugins_table.cursor_type = "row"
        plugins_table.add_columns("ID", "Name", "Category", "Ver", "Origin", "Status", "Description")
        self._track_task(asyncio.create_task(self.refresh_plugins_table()))

        bench_table = self.query_one("#benchmark_table", DataTable)
        bench_table.cursor_type = "row"
        bench_table.add_columns("Rank", "Model", "Avg Score", "Pass Rate", "Avg Latency", "Avg Cost", "Tasks")
        self._track_task(asyncio.create_task(self.refresh_benchmark_table()))

        await self.refresh_data()
        self.set_focus(table)
        self.set_interval(self.refresh_interval, self._scheduled_refresh)
        if not self.standalone:
            self._ws_task = self._track_task(asyncio.create_task(self.ws_client.run()))

    async def on_unmount(self) -> None:
        if self._ws_task and not self._ws_task.done():
            self._ws_task.cancel()
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
        await self.ws_client.close()
        await self.action_ctrl.close()

    # Delegated Controller Entrypoints
    def _is_input_focused(self) -> bool:
        return self.nav_ctrl.is_input_focused()

    def _refresh_status_bar(self) -> None:
        self.sync_ctrl.refresh_status_bar()

    def _scheduled_refresh(self) -> None:
        self.sync_ctrl.schedule_refresh()

    async def refresh_data(self) -> None:
        await self.sync_ctrl.refresh_data()

    async def refresh_plugins_table(self, force: bool = False) -> None:
        await self.pb_ctrl.refresh_plugins_table(force=force)

    async def refresh_benchmark_table(self) -> None:
        await self.pb_ctrl.refresh_benchmark_table()

    async def _dispatch_steer(self, msg: str, mode: str = "steer") -> None:
        await self.action_ctrl.dispatch_steer(msg, mode=mode)

    def set_theme(self, theme_name: str, persist: bool = True) -> bool:
        return self.nav_ctrl.set_theme(theme_name, persist=persist)

    def on_resize(self, event: events.Resize) -> None:
        self.nav_ctrl.handle_resize(event)

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        self.nav_ctrl.handle_tab_activated(event)

    def action_switch_tab(self) -> None:
        self.nav_ctrl.cycle_tab(1)

    def action_prev_tab(self) -> None:
        self.nav_ctrl.cycle_tab(-1)

    def action_tab_overview(self) -> None:
        self.nav_ctrl.switch_to("tab_overview")

    def action_tab_analysis(self) -> None:
        self.nav_ctrl.switch_to("tab_analysis")

    def action_tab_signals(self) -> None:
        self.nav_ctrl.switch_to("tab_signals")

    def action_tab_risk(self) -> None:
        self.nav_ctrl.switch_to("tab_risk")

    def action_tab_performance(self) -> None:
        self.nav_ctrl.switch_to("tab_performance")

    def action_tab_market(self) -> None:
        self.nav_ctrl.switch_to("tab_market")

    def action_tab_plugins(self) -> None:
        self.nav_ctrl.switch_to("tab_plugins")

    def action_tab_benchmark(self) -> None:
        self.nav_ctrl.switch_to("tab_benchmark")

    def action_tab_chat(self) -> None:
        self.nav_ctrl.switch_to("tab_chat")

    async def action_quit(self) -> None:
        if not self._is_input_focused():
            self.exit()

    async def action_force_quit(self) -> None:
        self.exit()

    async def action_refresh(self) -> None:
        if not self._is_input_focused():
            self.ws_client.safe_write_log("[cyan]\\[SYNC] Refreshing dashboard data...[/]")
            await self.refresh_data()

    async def _fetch_overview_data(self) -> Dict[str, Any]:
        return await self.sync_ctrl.fetch_overview_data()

    async def _fetch_data_from_db(self) -> Dict[str, Any]:
        return await self.sync_ctrl.fetch_data_from_db()

    async def _handle_ws_event(self, event: Dict[str, Any]) -> None:
        await self.ws_client.handle_event(event)

    async def action_focus_input(self) -> None:
        self.query_one("#cmd_input", Input).focus()

    async def action_blur_input(self) -> None:
        self.set_focus(None)

    def action_dequeue(self) -> None:
        restored = self.busy_buffer.dequeue_all()
        if restored:
            inp = self.query_one("#cmd_input", Input)
            inp.value = restored[-1]
            inp.focus()
            self.ws_client.safe_write_log(f"[cyan]Restored {len(restored)} message(s) from queue.[/]")
            self._refresh_status_bar()

    def _get_action_ctrl(self) -> TuiActionDispatcher:
        ctrl = getattr(self, "action_ctrl", None)
        if ctrl is None:
            ctrl = TuiActionDispatcher(self)
            self.action_ctrl = ctrl
        return ctrl

    async def action_pause(self, force_hotkey: bool = False) -> None:
        await self._get_action_ctrl().action_pause(force_hotkey=force_hotkey)

    async def action_toggle_pause(self) -> None:
        await self.action_pause()

    async def action_toggle_pause_force(self) -> None:
        await self.action_pause(force_hotkey=True)

    def action_kill(self, force_hotkey: bool = False) -> None:
        self._get_action_ctrl().action_kill(force_hotkey=force_hotkey)

    async def _execute_kill(self) -> None:
        await self._get_action_ctrl().execute_kill()

    async def _send_inline_chat(self, prompt: str) -> None:
        await self._get_action_ctrl().send_inline_chat(prompt)

    def action_emergency_kill(self) -> None:
        self.action_kill()

    def action_emergency_kill_force(self) -> None:
        self.action_kill(force_hotkey=True)

    async def action_chat(self) -> None:
        if not self._is_input_focused():
            from monika.interfaces.cli.tui_chat import ChatScreen

            await self.push_screen(ChatScreen(api_url=self.api_url, api_key=self.api_key))

    async def action_toggle_plugin(self) -> None:
        await self.pb_ctrl.action_toggle_plugin()

    def action_install_plugin(self) -> None:
        self.pb_ctrl.action_install_plugin()

    def action_help(self) -> None:
        from monika.interfaces.cli.overlays.help_modal import HelpModalScreen

        self.push_screen(HelpModalScreen())

    def action_command_palette(self) -> None:
        from monika.interfaces.cli.overlays.command_palette import CommandPaletteModalScreen

        def _on_palette_selected(cmd: Optional[str]) -> None:
            self.ws_client.flush_buffered_logs()
            if cmd:
                self._track_task(asyncio.create_task(self.action_ctrl.execute_palette_command(cmd)))

        self.push_screen(CommandPaletteModalScreen(), callback=_on_palette_selected)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        await self.action_ctrl.handle_input_submitted(event)
