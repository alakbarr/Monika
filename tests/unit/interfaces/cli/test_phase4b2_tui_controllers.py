# ==============================================================================
# File: tests/unit/interfaces/cli/test_phase4b2_tui_controllers.py
# Description: 100% stmt+branch coverage tests for cli/tui_app/ market_formatters, widgets, controllers
# ==============================================================================

from __future__ import annotations

import asyncio
import json
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from textual.app import App, ComposeResult
from textual.widgets import DataTable, Input, RichLog, Static, TabbedContent, TabPane

from monika.interfaces.cli.busy_input import BusyInputBuffer
from monika.interfaces.cli.theme import get_theme
from monika.interfaces.cli.tui_app.controllers import (
    TuiActionDispatcher,
    TuiDataSyncController,
    TuiNavigationController,
    TuiPluginsBenchmarkController,
    TuiStateStore,
    TuiWsClient,
)
from monika.interfaces.cli.tui_app.controllers.table_updaters import (
    update_performance_table,
    update_positions_table,
    update_risk_table,
    update_signals_table,
)
from monika.interfaces.cli.tui_app.market_formatters import build_calendar_rows, build_market_rates_rows
from monika.interfaces.cli.tui_app.widgets import (
    KillConfirmModalScreen,
    LiveTickerBanner,
    StatusBar,
    _resolve_terminal_width,
    _resolve_widget_theme,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("DASHBOARD_API_KEY", "MONIKA_API_URL", "TRADEAGENT_API_URL", "DASHBOARD_URL"):
        monkeypatch.delenv(k, raising=False)


# ---------------------------------------------------------------------------
# market_formatters.py & state_store.py
# ---------------------------------------------------------------------------


def test_market_formatters_and_state_store() -> None:
    t = get_theme()
    rows1 = build_market_rates_rows(
        {"fed_funds_rate": "5.25%"},
        {
            "spread_2s10s": -0.35,
            "is_inverted": True,
            "treasury_yields": [{"tenor": "10Y", "yield_percent": 4.2}],
        },
        {"current_value": 20, "classification": "Extreme Fear"},
        t,
    )
    assert len(rows1) == 4

    rows2 = build_market_rates_rows(
        {},
        {"spread_2s10s": 0.4, "is_inverted": False, "fed_funds_rate": "5.00%"},
        {"current_value": 75, "classification": "Greed"},
        t,
    )
    assert len(rows2) == 3

    rows3 = build_market_rates_rows(
        {},
        {"spread_2s10s": None, "is_inverted": None},
        {"current_value": 50, "classification": "Neutral"},
        t,
    )
    assert len(rows3) == 3

    rows4 = build_market_rates_rows({}, {}, {}, t)
    assert len(rows4) == 3

    cal = build_calendar_rows(
        [
            {
                "event_time": "2026-01-01T12:30:00Z",
                "currency": "usd",
                "event_name": "CPI",
                "impact": "HIGH",
                "forecast": "3.0%",
                "actual": "3.1%",
            },
            {"event_time": "2026-01-02", "currency": "eur", "event_name": "PMI", "impact": "MEDIUM"},
            {"event_time": "", "currency": "jpy", "event_name": "BoJ", "impact": "LOW"},
        ],
        t,
    )
    assert len(cal) == 3

    store = TuiStateStore(seen_activity_order=deque(maxlen=2))
    assert store.record_activity_id("a") is True
    assert store.record_activity_id("a") is False
    assert store.record_activity_id("b") is True
    assert store.record_activity_id("c") is True
    assert "a" not in store.seen_activity_ids


# ---------------------------------------------------------------------------
# widgets.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_widgets_and_kill_modal() -> None:
    banner = LiveTickerBanner()
    sb = StatusBar()
    assert _resolve_widget_theme(banner) == get_theme()
    assert _resolve_terminal_width(banner) == 100

    # Unmounted KillConfirmModalScreen error path
    km_unmounted = KillConfirmModalScreen()
    km_unmounted.on_mount()

    class _WidgetApp(App[Any]):
        def __init__(self, with_theme: bool = True) -> None:
            super().__init__()
            if with_theme:
                self.theme_pack = get_theme()
            self.terminal_width = 80
            self.results: list[Any] = []

        def compose(self) -> ComposeResult:
            yield LiveTickerBanner(id="b")
            yield StatusBar(id="s")

    app_narrow = _WidgetApp(with_theme=False)
    async with app_narrow.run_test(size=(90, 30)) as pilot:
        await pilot.pause()
        b = app_narrow.query_one("#b", LiveTickerBanner)
        s = app_narrow.query_one("#s", StatusBar)
        assert _resolve_widget_theme(b) == get_theme()
        assert _resolve_terminal_width(b) == 80

        # Empty quotes, compact=True, kill_switch=True, system_paused=True, auto_execute live
        b.update_status(
            real_count=1,
            paper_count=0,
            daily_pnl=-10.0,
            pnl_pct=-0.5,
            vix=22.5,
            kill_switch=True,
            system_paused=True,
            auto_execute=True,
            quotes={},
            pnl_history=[1.0, -2.0],
            vix_history=[20.0, 22.5],
            equity=10000.0,
        )
        # Quotes up/down/flat, wide mode, manual mode
        app_narrow.terminal_width = 120
        b.update_status(
            real_count=0,
            paper_count=1,
            daily_pnl=25.0,
            pnl_pct=None,
            vix=15.0,
            kill_switch=False,
            system_paused=False,
            auto_execute=True,
            quotes={"EURUSD": 1.1000},
            pnl_history=[1.0, 2.0],
            vix_history=[],
            equity=None,
        )
        b.update_status(
            real_count=0,
            paper_count=0,
            daily_pnl=0.0,
            pnl_pct=0.0,
            vix=None,
            kill_switch=False,
            system_paused=False,
            auto_execute=False,
            quotes={"EURUSD": 1.1050, "XAUUSD": 2300.0},
        )
        b.update_status(
            real_count=0,
            paper_count=0,
            daily_pnl=0.0,
            pnl_pct=0.0,
            vix=None,
            kill_switch=False,
            system_paused=False,
            auto_execute=False,
            quotes={"EURUSD": 1.1000, "XAUUSD": 2300.0},
        )

        # StatusBar: narrow (<90), wide (<110 & >=110), hours>0, context_max==0, pct>=80 / 50..80, T1/T2/T3
        s.update_metrics(
            10,
            1000,
            500,
            0.1,
            3665,
            "OK",
            context_used=180,
            context_max=200,
            busy_status="Steer",
            budget_tier="T1",
            terminal_width=80,
        )
        s.update_metrics(
            10,
            1000,
            500,
            0.1,
            65,
            "OK",
            context_used=120,
            context_max=200,
            busy_status="",
            budget_tier="T2",
            terminal_width=105,
        )
        s.update_metrics(
            10,
            1000,
            500,
            0.1,
            65,
            "OK",
            context_used=10,
            context_max=0,
            busy_status="",
            budget_tier="T3",
            terminal_width=120,
        )

        km1 = KillConfirmModalScreen()
        app_narrow.push_screen(km1, callback=app_narrow.results.append)
        await pilot.pause()
        await pilot.press("y")
        await pilot.pause()

        km2 = KillConfirmModalScreen()
        app_narrow.push_screen(km2, callback=app_narrow.results.append)
        await pilot.pause()
        km2.on_button_pressed(SimpleNamespace(button=SimpleNamespace(id="btn_confirm")))
        await pilot.pause()

        km3 = KillConfirmModalScreen()
        app_narrow.push_screen(km3, callback=app_narrow.results.append)
        await pilot.pause()
        km3.on_button_pressed(SimpleNamespace(button=SimpleNamespace(id="btn_cancel")))
        await pilot.pause()

        km4 = KillConfirmModalScreen()
        app_narrow.push_screen(km4, callback=app_narrow.results.append)
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()

    assert app_narrow.results == [True, True, False, False]


# ---------------------------------------------------------------------------
# table_updaters.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_table_updaters_all_branches() -> None:
    t = get_theme()

    class _TableApp(App[Any]):
        def __init__(self) -> None:
            super().__init__()
            self.terminal_width = 140
            self.daily_pnl = 15.0
            self.daily_pnl_pct: float | None = 1.5
            self._pnl_history: list[float] = [1.0, 2.0]
            self.kill_switch = False
            self.system_paused = False
            self._last_table_snapshots: dict[str, Any] = {}

        def compose(self) -> ComposeResult:
            yield DataTable(id="positions_table")
            yield DataTable(id="perf_table")
            yield Static(id="perf_sparkline")
            yield DataTable(id="signals_table")
            yield DataTable(id="risk_table")

    app = _TableApp()
    async with app.run_test(size=(150, 40)) as pilot:
        await pilot.pause()
        pos_tbl = app.query_one("#positions_table", DataTable)
        pos_tbl.add_columns("Symbol", "Side", "Lots", "Entry", "PnL")
        app._positions_narrow_mode = True  # triggers wide switch

        # Add initial rows (BUY & SELL, with/without SL/TP, negative PnL)
        positions = [
            {
                "id": 1,
                "symbol": "EURUSD",
                "direction": "BUY",
                "volume": 0.5,
                "entry_price": 1.1,
                "sl": 1.0,
                "tp": 1.2,
                "pnl": 20.0,
            },
            {
                "id": 2,
                "mt5_ticket": 99,
                "symbol": "XAUUSD",
                "side": "SELL",
                "lots": 0.2,
                "entry_price": 2300.0,
                "pnl": -5.0,
            },
        ]
        update_positions_table(app, positions, t)
        # Update existing + remove #2
        update_positions_table(app, [positions[0]], t)
        # Narrow switch + remove_row & update_cell error tolerance
        app.terminal_width = 100
        update_positions_table(app, [positions[0]], t)
        # Simulate error during remove_row and update_cell
        orig_remove = pos_tbl.remove_row
        orig_update = pos_tbl.update_cell
        pos_tbl.remove_row = lambda k: (_ for _ in ()).throw(RuntimeError("rm err"))
        pos_tbl.update_cell = lambda *a: (_ for _ in ()).throw(RuntimeError("uc err"))
        update_positions_table(app, [positions[0], positions[1]], t)
        update_positions_table(app, [positions[0]], t)
        pos_tbl.remove_row = orig_remove
        pos_tbl.update_cell = orig_update
        # Cover c_idx >= len(col_keys) false branch
        pos_tbl.columns.clear()
        update_positions_table(app, [positions[0]], t)

        # Performance table (with data, repeat snapshot dedup, None values + empty history, missing widget error)
        update_performance_table(
            app,
            {"performance": {"total_trades": 60, "win_rate_pct": 60.0, "profit_factor": 1.8, "consecutive_losses": 1}},
            {},
            t,
        )
        update_performance_table(
            app,
            {"performance": {"total_trades": 60, "win_rate_pct": 60.0, "profit_factor": 1.8, "consecutive_losses": 1}},
            {},
            t,
        )
        app.daily_pnl_pct = None
        app._pnl_history = []
        update_performance_table(app, {"performance": {}}, {}, t)

        # Signals table (BUY/SELL/HOLD, <=1.0 vs >1.0 confidence, snapshot dedup)
        app.query_one("#signals_table", DataTable).add_columns(
            "ID", "Sym", "Side", "Conf", "Entry", "SL", "TP", "St", "Ts"
        )
        sigs = [
            {
                "id": 1,
                "symbol": "EURUSD",
                "direction": "BUY",
                "confidence": 0.85,
                "entry": 1.1,
                "sl": 1.0,
                "tp": 1.2,
                "status": "ok",
                "timestamp": "t",
            },
            {
                "id": 2,
                "symbol": "XAUUSD",
                "side": "SELL",
                "confidence": 75,
                "price": 2300.0,
                "status": "new",
                "timestamp": "t",
            },
            {"id": 3, "symbol": "USDJPY", "direction": "HOLD", "confidence": 0.5, "status": "wait", "timestamp": "t"},
        ]
        update_signals_table(app, sigs, t)
        update_signals_table(app, sigs, t)

        # Risk table: dict checks (dict + bool), list checks, tuple, offline (daily_pnl_pct float pass/fail & None), narrow mode
        update_risk_table(
            app,
            {
                "scorecard": {
                    "checks": {
                        "very_long_risk_check_name_here": {
                            "passed": True,
                            "current_value": "OK",
                            "limit_value": "x" * 60,
                        },
                        "drawdown_limit": {"passed": False, "current_value": "BREACH", "limit_value": "3.5%"},
                        "numeric_metric": {"passed": True, "current_value": "12.5%", "limit_value": "no_digit_limit"},
                        "bool_true": True,
                        "bool_false": False,
                    }
                }
            },
            t,
        )
        # Repeat same snapshot -> dedup
        update_risk_table(
            app,
            {
                "scorecard": {
                    "checks": {
                        "very_long_risk_check_name_here": {
                            "passed": True,
                            "current_value": "OK",
                            "limit_value": "x" * 60,
                        },
                        "drawdown_limit": {"passed": False, "current_value": "BREACH", "limit_value": "3.5%"},
                        "numeric_metric": {"passed": True, "current_value": "12.5%", "limit_value": "no_digit_limit"},
                        "bool_true": True,
                        "bool_false": False,
                    }
                }
            },
            t,
        )
        app.terminal_width = 90  # narrow risk table
        update_risk_table(
            app,
            {
                "scorecard": {
                    "checks": [
                        {
                            "name": "long_check_name_exceeding_20",
                            "passed": True,
                            "current_value": "PASS",
                            "limit_value": "10",
                        }
                    ]
                }
            },
            t,
        )
        update_risk_table(app, {"scorecard": {"checks": "bad_type"}}, t)
        update_risk_table(app, {"scorecard": "unexpected_str"}, t)  # offline fallback with daily_pnl_pct=None
        app.daily_pnl_pct = -1.0
        app.kill_switch = True
        app.system_paused = True
        update_risk_table(app, {"scorecard": []}, t)
        app.daily_pnl_pct = -10.0  # dd_pass False
        update_risk_table(app, {"scorecard": []}, t)
        assert app.query_one("#signals_table", DataTable).row_count == 3
        assert "perf_table" in app._last_table_snapshots
        assert "risk_table" in app._last_table_snapshots

    # Error handling when queries fail
    bad_app = SimpleNamespace(
        query_one=lambda *a: (_ for _ in ()).throw(RuntimeError("no widget")), _last_table_snapshots={}
    )
    update_performance_table(bad_app, {}, {}, t)
    update_signals_table(bad_app, [], t)
    update_risk_table(bad_app, {}, t)
    assert bad_app._last_table_snapshots == {}


# ---------------------------------------------------------------------------
# controllers/navigation.py & ws_client.py & data_sync.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_navigation_controller_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    class _NavHost(App[Any]):
        def __init__(self) -> None:
            super().__init__()
            self.terminal_width = 140
            self._positions_narrow_mode = False
            self._tabs_mounted = False
            self.theme_pack = get_theme()
            self.nav = TuiNavigationController(self)
            self.refreshed: list[str] = []

        def _refresh_status_bar(self) -> None:
            self.refreshed.append("sb")

        async def refresh_data(self) -> None:
            self.refreshed.append("data")

        async def refresh_plugins_table(self) -> None:
            self.refreshed.append("plugins")

        async def refresh_benchmark_table(self) -> None:
            self.refreshed.append("bench")

        def _track_task(self, t: asyncio.Task[Any]) -> asyncio.Task[Any]:
            return t

        def compose(self) -> ComposeResult:
            with TabbedContent(id="main_tabs"):
                for tid in ("tab_overview", "tab_plugins", "tab_benchmark"):
                    with TabPane(tid, id=tid):
                        yield Static(tid)
            with Static(id="main_panels"):
                yield DataTable(id="positions_table")
                yield DataTable(id="signals_table")
            yield Input(id="cmd_input")

    app = _NavHost()
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        app.query_one("#positions_table", DataTable).add_columns(
            "ID", "Type", "Symbol", "Side", "Lots", "Entry", "SL", "TP", "PnL"
        )
        app.query_one("#signals_table", DataTable).add_columns(
            "ID", "Symbol", "Side", "Confidence", "Price", "SL", "TP", "Status", "Timestamp"
        )

        # Resize narrow (<100), wide (>=130), same mode (no rebuild)
        app.nav.handle_resize(SimpleNamespace(size=SimpleNamespace(width=80)))
        app.nav.handle_resize(SimpleNamespace(size=SimpleNamespace(width=80)))
        app.nav.handle_resize(SimpleNamespace(size=SimpleNamespace(width=140)))

        # cycle_tab (unfocused & focused) and active not in TAB_ORDER
        app.nav.cycle_tab(1)
        tabs = app.query_one("#main_tabs", TabbedContent)
        tabs.active = "tab_plugins"
        app.nav.switch_to("tab_plugins")
        app.nav.switch_to("tab_benchmark")

        # Tab activated
        app._tabs_mounted = False
        app.nav.handle_tab_activated(SimpleNamespace(tab=SimpleNamespace(id="tab_overview", label_text="Overview")))
        app.nav.handle_tab_activated(SimpleNamespace(tab=SimpleNamespace(id="tab_plugins", label_text="Plugins")))
        app.nav.handle_tab_activated(SimpleNamespace(tab=SimpleNamespace(id="tab_benchmark", label_text="Bench")))
        app.nav.handle_tab_activated(SimpleNamespace(tab=SimpleNamespace(id="tab_overview", label_text="Overview")))

        # Input focused guard
        app.query_one("#cmd_input", Input).focus()
        await pilot.pause()
        assert app.nav.is_input_focused() is True
        app.nav.cycle_tab(1)
        app.nav.switch_to("tab_overview", force=False)

        # set_theme valid & invalid
        assert app.nav.set_theme("nonexistent", persist=False) is False
        import monika.interfaces.cli.theme as cli_theme

        monkeypatch.setattr(cli_theme, "persist_theme_to_settings", lambda name: None)
        assert app.nav.set_theme("obsidian", persist=True) is True
        monkeypatch.setattr(cli_theme, "persist_theme_to_settings", lambda name: (_ for _ in ()).throw(OSError("ro")))
        assert app.nav.set_theme("alabaster", persist=True) is True
        await pilot.pause()

    # ImportError fallback for TextArea & disconnected app error branches
    import builtins

    orig_import = builtins.__import__

    def no_textarea(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:
        if name == "textual.widgets" and fromlist and "TextArea" in fromlist:
            raise ImportError("no TextArea")
        return orig_import(name, globals, locals, fromlist, level)

    dummy_app = SimpleNamespace(
        focused=None,
        is_running=False,
        _tabs_mounted=True,
        _positions_narrow_mode=False,
        _refresh_status_bar=lambda: None,
        _track_task=lambda t: t,
        query_one=lambda *a: (_ for _ in ()).throw(RuntimeError("no dom")),
        notify=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no notify")),
        stylesheet=SimpleNamespace(add_source=lambda s: (_ for _ in ()).throw(RuntimeError("css err"))),
        refresh_plugins_table=lambda: asyncio.sleep(0),
        refresh_benchmark_table=lambda: asyncio.sleep(0),
    )
    nav_dummy = TuiNavigationController(dummy_app)
    monkeypatch.setattr(builtins, "__import__", no_textarea)
    assert nav_dummy.is_input_focused() is False
    monkeypatch.setattr(builtins, "__import__", orig_import)

    nav_dummy.handle_resize(SimpleNamespace(size=SimpleNamespace(width=80)))
    nav_dummy.switch_to("tab_overview", force=True)
    nav_dummy.handle_tab_activated(SimpleNamespace(tab=SimpleNamespace(id="tab_overview", label_text="X")))
    assert nav_dummy.set_theme("obsidian", persist=False) is True

    # is_running=False resize with real table + set_theme without stylesheet/refresh_css & _refresh_status_bar error
    tbl_ok = SimpleNamespace(clear=lambda columns=False: None, add_columns=lambda *a: None, columns={})
    dummy_app3 = SimpleNamespace(
        focused=None,
        is_running=False,
        _positions_narrow_mode=False,
        _refresh_status_bar=lambda: None,
        query_one=lambda sel, *a: (
            tbl_ok
            if sel in ("#positions_table", "#signals_table")
            else SimpleNamespace(add_class=lambda c: None, remove_class=lambda c: None)
        ),
        stylesheet=SimpleNamespace(add_source=lambda s: None),
    )
    nav3 = TuiNavigationController(dummy_app3)
    nav3.handle_resize(SimpleNamespace(size=SimpleNamespace(width=80)))
    dummy_app3._refresh_status_bar = lambda: (_ for _ in ()).throw(RuntimeError("sb err"))
    assert nav3.set_theme("obsidian", persist=False) is True
    delattr(dummy_app3, "stylesheet")
    assert nav3.set_theme("obsidian", persist=False) is True

    # cycle_tab when active not in TAB_ORDER
    tabs_mock = SimpleNamespace(active="custom_tab")
    dummy_app2 = SimpleNamespace(focused=None, query_one=lambda *a: tabs_mock)
    TuiNavigationController(dummy_app2).cycle_tab(1)


@pytest.mark.asyncio
async def test_ws_client_and_data_sync_controllers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from monika.core import paths as core_paths

    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path)

    class _FakeLog:
        def __init__(self) -> None:
            self.lines: list[str] = []

        def write(self, msg: str) -> None:
            self.lines.append(msg)

    class _FakeTree:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def start_cycle(self, cid: str, sym: str) -> None:
            self.calls.append("start")

        def update_step(self, step: str, **kw: Any) -> None:
            self.calls.append("step")

        def complete_cycle(self, **kw: Any) -> None:
            self.calls.append("complete")

    act_log = _FakeLog()
    ana_log = _FakeLog()
    tree = _FakeTree()
    ticker = SimpleNamespace(update_status=lambda **kw: None)
    sb = SimpleNamespace(update_metrics=lambda **kw: None)

    class _MockApp:
        def __init__(self) -> None:
            self.standalone = False
            self.api_url = "http://127.0.0.1:8000"
            self.api_key = "k1"
            self.theme_pack = get_theme()
            self.state_store = TuiStateStore()
            self.busy_buffer = BusyInputBuffer()
            self.screen_stack = [self]
            self.is_running = True
            self._refresh_lock = asyncio.Lock()
            self._start_time = 0.0
            self._ws_status = "INIT"
            self._quotes: dict[str, float] = {}
            self._pnl_history: list[float] = []
            self._vix_history: list[float] = []
            self.real_count = 0
            self.paper_count = 0
            self.daily_pnl = 0.0
            self.daily_pnl_pct: float | None = None
            self.vix: float | None = None
            self.equity: float | None = None
            self.kill_switch = False
            self.system_paused = False
            self.auto_execute = False
            self._cached_tokens = 0
            self._input_tokens = 0
            self._output_tokens = 0
            self._cost_usd = 0.0
            self._context_used = 0
            self._context_max = 200000
            self._cache_hit_rate = 0.0
            self._budget_tier = "T1"
            self.terminal_width = 120
            self.refreshes = 0
            self.steers: list[tuple[str, str]] = []
            self._widgets: dict[str, Any] = {
                "#activity_log": act_log,
                "#analysis_detail_log": ana_log,
                "#cycle_tree": tree,
                "#ticker": ticker,
                "#status_bar": sb,
            }

        def query_one(self, sel: str, *a: Any) -> Any:
            if sel not in self._widgets:
                raise RuntimeError("missing")
            return self._widgets[sel]

        def _refresh_status_bar(self) -> None:
            sync.refresh_status_bar()

        async def refresh_data(self) -> None:
            self.refreshes += 1

        async def _dispatch_steer(self, msg: str, mode: str = "steer") -> None:
            self.steers.append((msg, mode))

        def _track_task(self, t: asyncio.Task[Any]) -> asyncio.Task[Any]:
            return t

        async def _fetch_overview_data(self) -> dict[str, Any]:
            return await sync.fetch_overview_data()

        async def _fetch_data_from_db(self) -> dict[str, Any]:
            return await sync.fetch_data_from_db()

    app = _MockApp()
    ws = TuiWsClient(app)
    sync = TuiDataSyncController(app)

    # Modal buffering & flush
    app.screen_stack = [app, object()]
    ws.safe_write_log("buffered_msg", "#activity_log")
    ws.safe_write_log("non_act_ignored", "#analysis_detail_log")
    ws.flush_buffered_logs()  # still modal
    app.screen_stack = [app]
    ws.flush_buffered_logs()
    assert "buffered_msg" in act_log.lines
    ws.flush_buffered_logs()  # empty buf early return

    # query_one failure fallback on safe_write_log & flush
    app.screen_stack = []
    orig_q = app.query_one
    app.query_one = lambda *a: (_ for _ in ()).throw(RuntimeError("no q"))
    ws.safe_write_log("err_buf", "#activity_log")
    ws.safe_write_log("err_other", "#analysis_detail_log")
    ws.flush_buffered_logs()
    app.query_one = orig_q
    ws.flush_buffered_logs()

    # handle_event all types
    from monika.interfaces.cli.busy_input import InputDelivery

    app.busy_buffer.submit("s_msg", InputDelivery.STEER)
    app.busy_buffer.submit("f_msg", InputDelivery.FOLLOW_UP)

    await ws.handle_event({"type": "tick", "payload": {"symbol": "EURUSD", "bid": 1.1}})
    await ws.handle_event({"type": "tick", "payload": {"symbol": "EURUSD"}})  # bid None
    await ws.handle_event({"type": "order_state_change", "payload": {}})
    await ws.handle_event({"type": "trade_approved", "payload": {"symbol": "EURUSD", "volume": 0.1}})
    await ws.handle_event({"type": "analysis_cycle_start", "payload": {"cycle_id": "1", "symbol": "EURUSD"}})
    await ws.handle_event({"type": "analysis_step_start", "payload": {"step": "macro"}})
    app.busy_buffer.steer_queue.clear()
    await ws.handle_event({"type": "analysis_step_start", "payload": {"step": "macro2"}})  # empty steer_queue
    app.busy_buffer.steer_queue.append("")
    await ws.handle_event({"type": "analysis_step_start", "payload": {"step": "macro3"}})  # falsy steer
    app.busy_buffer.submit("s_msg2", InputDelivery.STEER)
    await ws.handle_event(
        {
            "type": "analysis_step_complete",
            "payload": {"step": "macro", "duration_ms": 500, "input_tokens": 10, "output_tokens": 5},
        }
    )
    await ws.handle_event(
        {"type": "analysis_step_complete", "payload": {"step": "macro2", "duration_ms": 500}}
    )  # empty steer_queue
    app.busy_buffer.steer_queue.append("")
    await ws.handle_event(
        {"type": "analysis_step_complete", "payload": {"step": "macro3", "duration_ms": 500}}
    )  # falsy steer
    app.busy_buffer.followup_queue.append("")
    await ws.handle_event(
        {"type": "analysis_cycle_complete", "payload": {"decision": "HOLD", "outcome_details": "flat"}}
    )
    await ws.handle_event({"type": "unknown", "payload": {}})

    # Query failures inside handle_event
    app.query_one = lambda *a: (_ for _ in ()).throw(RuntimeError("missing"))
    await ws.handle_event({"type": "tick", "payload": {"symbol": "EURUSD", "bid": 1.2}})
    await ws.handle_event({"type": "analysis_cycle_start", "payload": {}})
    await ws.handle_event({"type": "analysis_step_start", "payload": {"step": "x"}})
    await ws.handle_event({"type": "analysis_step_complete", "payload": {"step": "x", "duration_s": 1.0}})
    await ws.handle_event({"type": "analysis_cycle_complete", "payload": {}})
    app.query_one = orig_q

    # ws.run standalone
    app.standalone = True
    await ws.run()

    # ws.run live: TEXT (valid & invalid JSON), CLOSED, connection error + backoff, CancelledError
    app.standalone = False
    ws_cycles = [0]

    class _FakeWSStream:
        def __init__(self, msgs: list[Any]) -> None:
            self._msgs = msgs

        async def __aenter__(self) -> _FakeWSStream:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        def __aiter__(self) -> _FakeWSStream:
            self._it = iter(self._msgs)
            return self

        async def __anext__(self) -> Any:
            try:
                return next(self._it)
            except StopIteration:
                raise StopAsyncIteration

    class _FakeWSSession:
        closed = False

        def ws_connect(self, *a: Any, **k: Any) -> Any:
            ws_cycles[0] += 1
            if ws_cycles[0] == 1:
                return _FakeWSStream(
                    [
                        SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "unknown"})),
                        SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data="{bad json"),
                        SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=b"x"),
                    ]
                )
            if ws_cycles[0] == 2:
                return _FakeWSStream([SimpleNamespace(type=aiohttp.WSMsgType.CLOSED, data="")])
            if ws_cycles[0] == 3:
                raise OSError("conn err")
            raise asyncio.CancelledError()

        async def close(self) -> None:
            self.closed = True

    ws._session = None  # cover line 75 (creating new session)
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: _FakeWSSession())

    async def fast_sleep(sec: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    with pytest.raises(asyncio.CancelledError):
        await ws.run()

    ws_cycles[0] = 0
    ws._session = _FakeWSSession()  # cover 74->77 (reusing existing open session)
    with pytest.raises(asyncio.CancelledError):
        await ws.run()

    # Auth rejection (close_code=1008): sleeps >=15s and stops after 5 consecutive rejections without 0ms spin
    sleep_calls: list[float] = []

    async def record_sleep(sec: float) -> None:
        sleep_calls.append(sec)

    class _Fake1008Stream(_FakeWSStream):
        close_code = 1008

    class _Fake1008Session:
        closed = False

        def ws_connect(self, *a: Any, **k: Any) -> Any:
            return _Fake1008Stream([])

        async def close(self) -> None:
            self.closed = True

    fake_1008_session = _Fake1008Session()
    app.api_key = ""
    ws._session = fake_1008_session
    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    await ws.run()
    assert len(sleep_calls) == 4
    assert all(s >= 15.0 for s in sleep_calls)
    assert app._ws_status == "[ERROR] Unauthorized (Polling)"
    assert fake_1008_session.closed is True
    assert ws._session is None
    await ws.close()

    # data_sync: schedule_refresh, refresh_data lock & error, fetch_overview_data API & DB
    app.is_running = False
    sync.schedule_refresh()
    app.is_running = True
    sync.schedule_refresh()
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: SimpleNamespace(is_closed=lambda: True))
    sync.schedule_refresh()
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(RuntimeError("no loop")))
    sync.schedule_refresh()

    async with app._refresh_lock:
        await sync.refresh_data()  # locked skip

    # fetch_overview_data API 200 & non-200 & exception -> DB fallback
    class _SyncResp:
        def __init__(self, status: int, data: Any) -> None:
            self.status = status
            self._data = data

        async def json(self) -> Any:
            return self._data

        async def __aenter__(self) -> _SyncResp:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

    class _SyncHTTP:
        def __init__(self, status: int = 200, boom: bool = False) -> None:
            self._status = status
            self._boom = boom

        def get(self, url: str) -> _SyncResp:
            if self._boom:
                raise RuntimeError("http err")
            if "positions" in url or "activity" in url or "signals" in url or "scorecard" in url or "calendar" in url:
                return _SyncResp(self._status, [])
            return _SyncResp(self._status, {})

        async def __aenter__(self) -> _SyncHTTP:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: _SyncHTTP(200))
    res_api = await sync.fetch_overview_data()
    assert res_api["source"] == "api"

    from monika.application.services.cli_runtime_service import CliRuntimeService
    import monika.core.config.settings as cfg_settings

    monkeypatch.setattr(cfg_settings, "load_settings", lambda: {})

    async def fake_db_snap(s: Any) -> dict[str, Any]:
        return {"source": "db", "overview": {}, "positions": [], "activity": [], "tokens": {}, "signals": []}

    monkeypatch.setattr(CliRuntimeService, "get_tui_db_snapshot", staticmethod(fake_db_snap))
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: _SyncHTTP(500))
    assert (await sync.fetch_overview_data())["source"] == "db"

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: (_ for _ in ()).throw(RuntimeError("session err")))
    assert (await sync.fetch_overview_data())["source"] == "db"

    app.standalone = True
    assert (await sync.fetch_overview_data())["source"] == "db"

    async def boom_db(s: Any) -> dict[str, Any]:
        raise RuntimeError("db down")

    monkeypatch.setattr(CliRuntimeService, "get_tui_db_snapshot", staticmethod(boom_db))
    assert (await sync.fetch_data_from_db())["source"] == "db"

    # update_ui_state full branches (delattr _last_table_snapshots, vix, equity, activity categories, tokens budget tiers, market tables)
    delattr(app, "_last_table_snapshots")
    monkeypatch.setattr(
        CliRuntimeService,
        "get_context_tracker_summary",
        staticmethod(lambda: {"used_tokens": 100, "max_context_window": 1000, "cache_hit_rate": 50.0}),
    )

    # Add dummy table mocks
    class _FakeDT:
        row_count = 0

        def __init__(self) -> None:
            self.columns = {"a": 1, "b": 2, "c": 3, "d": 4}
            self.rows: dict[Any, Any] = {}

        def clear(self, columns: bool = False) -> None:
            self.row_count = 0

        def add_columns(self, *a: Any) -> None:
            pass

        def add_row(self, *a: Any, key: Any = None) -> Any:
            self.row_count += 1
            return key

        def add_rows(self, rows: Any) -> None:
            self.row_count += len(rows)

    for tid in (
        "#positions_table",
        "#perf_table",
        "#signals_table",
        "#risk_table",
        "#market_rates_table",
        "#market_table",
    ):
        app._widgets[tid] = _FakeDT()
    app._widgets["#perf_sparkline"] = SimpleNamespace(update=lambda txt: None)

    sync.update_ui_state(
        {
            "overview": {"daily_pnl": 10.0, "vix": 20.0, "equity": 5000.0},
            "positions": [{"id": 1, "type": "PAPER", "symbol": "EURUSD"}],
            "activity": [
                {"id": "a1", "timestamp": "2026-01-01T10:00:00Z", "category": "error", "description": "fail"},
                {"id": "a1", "timestamp": "2026-01-01T10:00:00Z", "category": "error", "description": "dup"},
                {"id": "a2", "timestamp": "", "category": "trade", "description": "buy"},
            ],
            "tokens": {
                "total_input_tokens": 100,
                "total_output_tokens": 50,
                "total_cached_tokens": 20,
                "total_cost_usd": 6.0,
            },
            "yields": {"spread_2s10s": 0.2, "is_inverted": False, "treasury_yields": []},
            "fear_greed": {"current_value": 50},
            "calendar": [{"event_time": "2026-01-01T12:00:00Z", "currency": "USD", "event_name": "NFP"}],
        }
    )
    # Repeat market tables for snapshot hit + tokens cost > 3.0 & context_tracker exception
    monkeypatch.setattr(
        CliRuntimeService,
        "get_context_tracker_summary",
        staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("ctx err"))),
    )
    sync.update_ui_state(
        {
            "overview": {"daily_pnl": 10.0},
            "positions": [],
            "activity": [],
            "tokens": {"total_input_tokens": 0, "total_output_tokens": 0, "total_cost_usd": 4.0},
            "yields": {"spread_2s10s": 0.2, "is_inverted": False, "treasury_yields": []},
            "fear_greed": {"current_value": 50},
            "calendar": [{"event_time": "2026-01-01T12:00:00Z", "currency": "USD", "event_name": "NFP"}],
        }
    )

    # refresh_data exception & missing market tables error
    app._widgets.pop("#market_rates_table")
    app._widgets.pop("#market_table")
    app._widgets.pop("#status_bar")
    sync.update_ui_state({"overview": {}, "positions": [], "activity": [], "tokens": {}})
    app._fetch_overview_data = lambda: (_ for _ in ()).throw(RuntimeError("sync boom"))
    await sync.refresh_data()
